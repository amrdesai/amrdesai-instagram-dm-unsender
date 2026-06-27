import json
import queue
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from flask import Flask, Response, jsonify, render_template, request, stream_with_context
from instagrapi.exceptions import ChallengeRequired, TwoFactorRequired

from unsend_service import (
    BOUNDARY_DELETE_BELOW_ANCHOR,
    BOUNDARY_STOP_AT_MARKER,
    UnsendConfig,
    UnsendService,
)

app = Flask(__name__)
service = UnsendService()

_job_lock = threading.Lock()
_job_state: Dict[str, Any] = {
    "status": "idle",
    "result": None,
    "error": None,
}
_cancel_event = threading.Event()
_log_queue: queue.Queue = queue.Queue()
_log_history: List[str] = []
_log_history_max = 500
_job_thread: Optional[threading.Thread] = None


def _emit_log(line: str) -> None:
    _log_history.append(line)
    if len(_log_history) > _log_history_max:
        del _log_history[: len(_log_history) - _log_history_max]
    _log_queue.put(line)


def _cancel_check() -> bool:
    return _cancel_event.is_set()


def _parse_text_list(raw: Any, fallback_single: str = "") -> List[str]:
    if isinstance(raw, list):
        return [str(v).strip() for v in raw if str(v).strip()]
    if isinstance(raw, str):
        lines = [line.strip() for line in raw.splitlines()]
        return [line for line in lines if line]
    if fallback_single.strip():
        return [fallback_single.strip()]
    return []


def _parse_stop_before_date(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _config_from_request(data: Dict[str, Any]) -> UnsendConfig:
    stop_text_legacy = data.get("stop_text", "")
    stop_texts = _parse_text_list(data.get("stop_texts"), stop_text_legacy or "Hello, how are you!")
    skip_texts = _parse_text_list(data.get("skip_texts", ""))

    boundary_mode = data.get("boundary_mode", BOUNDARY_STOP_AT_MARKER)
    if boundary_mode not in (BOUNDARY_STOP_AT_MARKER, BOUNDARY_DELETE_BELOW_ANCHOR):
        boundary_mode = BOUNDARY_STOP_AT_MARKER

    return UnsendConfig(
        target_username=data.get("target_username", "").strip(),
        boundary_mode=boundary_mode,
        stop_texts=stop_texts,
        skip_texts=skip_texts,
        anchor_text=(data.get("anchor_text") or "").strip(),
        stop_before_date=_parse_stop_before_date(data.get("stop_before_date")),
        min_delay=float(data.get("min_delay", 12)),
        max_delay=float(data.get("max_delay", 35)),
        dry_run=bool(data.get("dry_run", False)),
        max_unsends=int(data.get("max_unsends", 50)),
    )


def _validate_config(config: UnsendConfig) -> Optional[str]:
    if not config.target_username:
        return "Target username is required."
    if config.boundary_mode == BOUNDARY_DELETE_BELOW_ANCHOR and not config.anchor_text:
        return "Anchor text is required for delete-below-anchor mode."
    if config.min_delay < 0 or config.max_delay < 0:
        return "Delays must be non-negative."
    if config.min_delay > config.max_delay:
        return "Min delay cannot exceed max delay."
    if config.max_unsends < 1:
        return "Max unsends must be at least 1."
    return None


def _set_job_status(status: str, result=None, error: Optional[str] = None) -> None:
    with _job_lock:
        _job_state["status"] = status
        _job_state["result"] = asdict(result) if result else None
        _job_state["error"] = error


def _run_job(config: UnsendConfig, preview: bool) -> None:
    try:
        _set_job_status("running")
        if preview:
            result = service.preview(config, emit=_emit_log, cancel_check=_cancel_check)
        else:
            result = service.unsend(config, emit=_emit_log, cancel_check=_cancel_check)

        if _cancel_check():
            _emit_log("Job stopped by user.")
            _set_job_status("stopped", result=result)
        else:
            parts = [
                f"preview: {result.preview_count}",
                f"unsent: {result.unsent_count}",
            ]
            if result.stopped_at_marker:
                parts.append("hit stop marker")
            if result.stopped_at_date:
                parts.append("hit stop date")
            if result.anchor_reached:
                parts.append("anchor reached")
            _emit_log(f"Finished — {', '.join(parts)}")
            _set_job_status("completed", result=result)
    except Exception as exc:
        _emit_log(f"Job failed: {exc}")
        _set_job_status("error", error=str(exc))
    finally:
        _log_queue.put(None)


def _start_job(config: UnsendConfig, preview: bool) -> Optional[str]:
    global _job_thread

    with _job_lock:
        if _job_state["status"] == "running":
            return "A job is already running."

    if not service.logged_in:
        return "Not logged in."

    err = _validate_config(config)
    if err:
        return err

    _cancel_event.clear()
    _log_history.clear()
    while not _log_queue.empty():
        try:
            _log_queue.get_nowait()
        except queue.Empty:
            break

    _job_thread = threading.Thread(
        target=_run_job,
        args=(config, preview),
        daemon=True,
    )
    _job_thread.start()
    return None


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    with _job_lock:
        state = dict(_job_state)
    state.update(service.get_status())
    return jsonify(state)


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    verification_code = (data.get("verification_code") or "").strip() or None

    if not username or not password:
        return jsonify({"ok": False, "error": "Username and password are required."}), 400

    try:
        message = service.login(username, password, verification_code=verification_code)
        return jsonify({"ok": True, "message": message, **service.get_status()})
    except TwoFactorRequired:
        return jsonify({
            "ok": False,
            "error": "Two-factor code required.",
            "needs_2fa": True,
        }), 401
    except ChallengeRequired as exc:
        return jsonify({"ok": False, "error": str(exc)}), 403
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/preview", methods=["POST"])
def api_preview():
    config = _config_from_request(request.get_json(silent=True) or {})
    err = _start_job(config, preview=True)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "message": "Preview started."})


@app.route("/api/start", methods=["POST"])
def api_start():
    config = _config_from_request(request.get_json(silent=True) or {})
    err = _start_job(config, preview=False)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "message": "Unsend job started."})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    _cancel_event.set()
    return jsonify({"ok": True, "message": "Stop requested."})


@app.route("/api/progress")
def api_progress():
    def generate():
        last_idx = 0
        while True:
            while last_idx < len(_log_history):
                line = _log_history[last_idx]
                last_idx += 1
                yield f"data: {json.dumps({'line': line})}\n\n"

            with _job_lock:
                status = _job_state["status"]

            if status in ("completed", "stopped", "error", "idle") and last_idx >= len(_log_history):
                payload = {"done": True, "status": status}
                if _job_state.get("result"):
                    payload["result"] = _job_state["result"]
                if _job_state.get("error"):
                    payload["error"] = _job_state["error"]
                yield f"data: {json.dumps(payload)}\n\n"
                break

            try:
                line = _log_queue.get(timeout=1.0)
                if line is None:
                    with _job_lock:
                        status = _job_state["status"]
                    payload = {"done": True, "status": status}
                    if _job_state.get("result"):
                        payload["result"] = _job_state["result"]
                    if _job_state.get("error"):
                        payload["error"] = _job_state["error"]
                    yield f"data: {json.dumps(payload)}\n\n"
                    break
                yield f"data: {json.dumps({'line': line})}\n\n"
            except queue.Empty:
                yield ": keepalive\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":
    service.load_session()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
