"""Pack browser rung -- runs as a disposable child process (one JSON in, one out).

Same contract as ``core/browser_worker.py``: the parent enforces a deadline, so a
hung browser costs one killed child instead of a hung agent turn.

What this adds over the Playwright rung: a browser the pack owns (its own profile
and control port), traffic captured into a replayable store, and sessions that can
be *applied* -- cookies, DOM storage and IndexedDB -- before the first navigation,
so a logged-in view can be rendered without a human at the keyboard.

Ops: render, session_list, session_capture, session_show, session_fork,
     replay_send, replay_diff
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import time
import traceback


def _resolve_pack_home() -> str:
    env_home = (os.environ.get("NETCRAWLER_PACK_HOME") or "").strip()
    if env_home:
        return env_home
    for candidate in (r"S:\Hermes\browser-pack", r"D:\Hermes\browser-pack"):
        if os.path.isdir(candidate):
            return candidate
    return r"S:\Hermes\browser-pack"


PACK_HOME = _resolve_pack_home()
if PACK_HOME not in sys.path:
    sys.path.insert(0, PACK_HOME)

try:
    from base_spine import CDP, collect, launch          # noqa: E402
    import session as pack_session                       # noqa: E402
    import repeater as pack_repeater                     # noqa: E402
    IMPORT_ERROR = ""
except Exception as exc:                                  # pragma: no cover
    IMPORT_ERROR = f"{type(exc).__name__}: {exc}"


def _fail(message, code="pack_unavailable"):
    return {"ok": False, "error": {"code": code, "message": message}}


def _port():
    return random.randint(9300, 9399)


def _profile(tag="plugin"):
    path = os.path.join(PACK_HOME, "profiles", f"{tag}-{int(time.time())}-{random.randint(100, 999)}")
    os.makedirs(path, exist_ok=True)
    return path


def _close(proc, version, profile_dir=""):
    try:
        pack_session.close_browser(proc, version)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    if profile_dir:
        shutil.rmtree(profile_dir, ignore_errors=True)


def _apply_session(cdp, bundle):
    """Push a bundle into a browser that has not navigated yet. Returns counts."""
    counts = {"cookies": 0, "storage": 0, "indexeddb": 0, "failed": []}
    try:
        ok, failed = pack_session.apply_cookies(cdp, bundle.cookies)
        counts["cookies"] = ok
        counts["failed"].extend(failed)
    except Exception as exc:
        counts["failed"].append(f"cookies: {exc}")
    return counts


def op_render(request):
    url = request.get("url") or ""
    if not url:
        return _fail("render needs a url", "bad_url")
    session_id = request.get("session") or ""
    headless = request.get("headless", True)
    max_flows = int(request.get("max_flows") or 120)

    bundle = None
    if session_id:
        try:
            bundle = pack_session.load(session_id)
        except SystemExit as exc:
            return _fail(f"session not found: {exc}", "bad_session")

    profile = _profile("render")
    proc, version, ws_url = launch(url, profile, visible=not headless, port=_port())
    cdp = CDP(ws_url)
    try:
        cdp.call("Page.enable")
        cdp.call("Network.enable")
        if bundle is not None:
            ok, _failed = pack_session.apply_cookies(cdp, bundle.cookies)
            pack_session.visit(cdp, url)
            pack_session.apply_storage(cdp, bundle.storage)
            pack_session.apply_indexeddb(cdp, bundle.indexeddb)
            pack_session.visit(cdp, url)
        else:
            pack_session.visit(cdp, url)

        html = cdp.call("Runtime.evaluate",
                        expression="document.documentElement.outerHTML",
                        returnByValue=True).get("result", {}).get("value") or ""
        text = cdp.call("Runtime.evaluate", expression="document.body ? document.body.innerText : ''",
                        returnByValue=True).get("result", {}).get("value") or ""
        title = cdp.call("Runtime.evaluate", expression="document.title",
                         returnByValue=True).get("result", {}).get("value") or ""
        final_url = cdp.call("Runtime.evaluate", expression="location.href",
                             returnByValue=True).get("result", {}).get("value") or url
        status = 0
        headers = {}
        for event in cdp.events:
            if event.get("method") == "Network.responseReceived":
                params = event.get("params", {})
                if params.get("type") == "Document":
                    response = params.get("response", {})
                    status = int(response.get("status") or 0)
                    headers = response.get("headers") or {}
                    break

        flows = collect(cdp.events)[:max_flows]
        capture_id = 0
        try:
            capture_id = pack_repeater.store_capture(final_url, flows, session_id)
        except Exception:
            capture_id = 0
    finally:
        _close(proc, version, profile)

    return {
        "ok": True,
        "url": url,
        "final_url": final_url,
        "status": status,
        "title": title,
        "html": html,
        "text": text,
        "headers": headers,
        "session_used": bundle.short if bundle is not None else "",
        "capture_id": capture_id,
        "flows": [
            {"method": f.get("method"), "url": f.get("url"), "status": f.get("status"),
             "mime": f.get("mime")}
            for f in flows
        ],
    }


def op_session_list(request):
    items = []
    directory = pack_session.SESSIONS_DIR
    if os.path.isdir(directory):
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".session"):
                continue
            try:
                bundle = pack_session.load(name)
            except SystemExit:
                continue
            items.append({
                "id": bundle.short,
                "label": bundle.meta.get("label") or "",
                "url": bundle.meta.get("url") or "",
                "captured_at": bundle.meta.get("captured_at") or "",
                "cookies": len(bundle.cookies),
                "storage": len(bundle.storage),
                "indexeddb": len(bundle.indexeddb),
                "omissions": [p for p, _ in bundle.omissions],
            })
    return {"ok": True, "sessions": items}


def op_session_capture(request):
    url = request.get("url") or ""
    if not url:
        return _fail("capture needs a url", "bad_url")
    wait_s = float(request.get("wait_s") or 3.0)
    label = request.get("label") or ""
    profile = _profile("capture")
    proc, version, ws_url = launch(url, profile, visible=False, port=_port())
    cdp = CDP(ws_url)
    try:
        cdp.call("Page.enable")
        cdp.call("Network.enable")
        pack_session.visit(cdp, url)
        cdp.pump(max(0.0, min(wait_s, 60.0)))
        bundle = pack_session.capture(cdp, url, label=label)
    finally:
        _close(proc, version, profile)
    pack_session.save(bundle)
    return {
        "ok": True,
        "id": bundle.short,
        "full_id": bundle.id,
        "cookies": len(bundle.cookies),
        "storage": len(bundle.storage),
        "indexeddb": len(bundle.indexeddb),
        "omissions": [p for p, _ in bundle.omissions],
    }


def op_session_show(request):
    token = request.get("id") or ""
    try:
        bundle = pack_session.load(token)
    except SystemExit as exc:
        return _fail(str(exc), "bad_session")
    return {
        "ok": True,
        "id": bundle.short,
        "full_id": bundle.id,
        "meta": bundle.meta,
        "cookies": [{"name": c.get("name"), "domain": c.get("domain"),
                     "httpOnly": bool(c.get("httpOnly"))} for c in bundle.cookies],
        "storage": [{"origin": o, "kind": k, "key": key} for o, k, key, _ in bundle.storage],
        "indexeddb": [{"origin": o, "db": db, "store": st, "key": key}
                      for o, db, st, key, _ in bundle.indexeddb],
        "omissions": bundle.omissions,
    }


def op_session_fork(request):
    token = request.get("id") or ""
    url = request.get("url") or ""
    try:
        bundle = pack_session.load(token)
    except SystemExit as exc:
        return _fail(str(exc), "bad_session")
    profile = _profile("fork")
    proc, version, ws_url = launch("about:blank", profile, visible=False, port=_port())
    cdp = CDP(ws_url)
    try:
        cdp.call("Page.enable")
        cookies_ok, cookies_failed = pack_session.apply_cookies(cdp, bundle.cookies)
        if url:
            pack_session.visit(cdp, url)
        storage_ok, _sf = pack_session.apply_storage(cdp, bundle.storage)
        idb_ok, idb_failed = pack_session.apply_indexeddb(cdp, bundle.indexeddb)
        if url:
            pack_session.visit(cdp, url)
        text = pack_session.page_text(cdp) if url else ""
        final_url = cdp.call("Runtime.evaluate", expression="location.href",
                             returnByValue=True).get("result", {}).get("value") or ""
    finally:
        _close(proc, version, profile)
    return {
        "ok": True,
        "id": bundle.short,
        "url": url,
        "final_url": final_url,
        "applied": {"cookies": cookies_ok, "cookies_failed": cookies_failed,
                    "storage": storage_ok, "indexeddb": idb_ok,
                    "indexeddb_failed": idb_failed},
        "omissions": [p for p, _ in bundle.omissions],
        "text": (text or "")[:4000],
    }


def op_session_lineage(request):
    token = request.get("id") or ""
    try:
        bundle = pack_session.load(token)
    except SystemExit as exc:
        return _fail(str(exc), "bad_session")
    events = pack_session.lineage_events(bundle.id)
    return {
        "ok": True,
        "id": bundle.short,
        "ancestors": pack_session.ancestors(bundle.id),
        "children": pack_session.children(bundle.id),
        "edges": pack_session.edge_payloads(bundle.id),
        "events": [
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
             "event": event, "bundle": bundle_id, "parent": parent,
             "url": url, "note": note,
             "detail": pack_session._parse_detail(detail)}
            for _id, ts, event, bundle_id, parent, url, note, detail in events
        ],
    }


def op_replay_send(request):
    record = {"method": request.get("method") or "GET",
              "url": request.get("url") or "",
              "req_headers_items": [(k, v) for k, v in (request.get("headers") or [])],
              "body": request.get("body")}
    from_capture, from_flow = 0, -1
    capture_id = request.get("capture_id")
    if capture_id:
        try:
            flow = pack_repeater.load_flow(int(capture_id), int(request.get("flow") or 0))
        except SystemExit as exc:
            return _fail(str(exc), "bad_capture")
        record = {"method": flow.get("method"), "url": flow.get("url"),
                  "req_headers_items": list((flow.get("req_headers") or {}).items()),
                  "body": flow.get("post_data") or None}
        from_capture, from_flow = int(capture_id), int(request.get("flow") or 0)

    mutations = request.get("mutations") or {}
    record, applied = pack_repeater.mutate(
        record,
        method=mutations.get("method"),
        url=mutations.get("url"),
        set_headers=mutations.get("set_headers"),
        drop_headers=mutations.get("drop_headers"),
        header_order=mutations.get("header_order"),
        body=mutations.get("body"),
        body_replace=tuple(mutations["body_replace"])
        if mutations.get("body_replace") else None,
    )
    replay_id, response = pack_repeater.record_send(
        record, label=request.get("label") or "", parent_id=int(request.get("parent") or 0),
        from_capture=from_capture, from_flow=from_flow, mutations=applied,
        timeout=float(request.get("timeout_s") or 30))
    return {
        "ok": True,
        "replay_id": replay_id,
        "status": response.get("status"),
        "bytes": len(response.get("resp_body") or ""),
        "elapsed_ms": response.get("elapsed_ms"),
        "error": response.get("error") or "",
        "mutations": applied,
        "body_preview": (response.get("resp_body") or "")[:1500],
    }


def op_replay_diff(request):
    try:
        a = int(request.get("a") or 0)
        b = int(request.get("b") or 0)
        return {"ok": True, "diff": pack_repeater.diff(a, b)}
    except SystemExit as exc:
        return _fail(str(exc), "bad_replay")


OPS = {
    "render": op_render,
    "session_list": op_session_list,
    "session_capture": op_session_capture,
    "session_show": op_session_show,
    "session_fork": op_session_fork,
    "session_lineage": op_session_lineage,
    "replay_send": op_replay_send,
    "replay_diff": op_replay_diff,
}


def main():
    raw = sys.stdin.read()
    try:
        request = json.loads(raw or "{}")
    except ValueError as exc:
        print(json.dumps(_fail(f"bad request json: {exc}", "bad_request")))
        return
    if IMPORT_ERROR:
        print(json.dumps(_fail(f"pack import failed: {IMPORT_ERROR} (pack home "
                               f"{PACK_HOME})")))
        return
    op = OPS.get(request.get("op") or "")
    if op is None:
        print(json.dumps(_fail(f"unknown op {request.get('op')!r}", "bad_op")))
        return
    try:
        payload = op(request)
    except Exception as exc:
        payload = _fail(f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1200:]}",
                        "worker_crashed")
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
