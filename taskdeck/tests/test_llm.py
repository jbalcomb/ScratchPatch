import pytest

from taskdeck.core import StepError
from taskdeck.shared import llm
from taskdeck.shared.http import HttpError

LOCAL = llm.ModelEndpoint("AI Workstation", "http://ws:8080/v1/chat/completions", "local")
CLOUD = llm.ModelEndpoint("Gemini", llm.GEMINI_URL, "gemini-flash-latest", api_key="KEY", timeout=60)


def reply(content):
    return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def net(monkeypatch):
    """Fake network: `up` hosts are reachable; `answers` maps URL -> reply or exception."""
    state = {"up": {"ws", "generativelanguage.googleapis.com"}, "answers": {}, "sent": []}

    def fake_reachable(url, timeout=3):
        return any(h in url for h in state["up"])

    def fake_post(url, body, headers=None, timeout=30):
        state["sent"].append({"url": url, "body": body, "headers": headers, "timeout": timeout})
        ans = state["answers"][url]
        if isinstance(ans, Exception):
            raise ans
        return ans

    monkeypatch.setattr(llm, "reachable", fake_reachable)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "post_json", fake_post)
    return state


def test_parse_json_with_stray_text():
    assert llm.parse_json_object('Sure!\n```json\n{"day": 16}\n```') == {"day": 16}


@pytest.mark.parametrize("content", ["no json here", "{not: valid}", ""])
def test_garbage_reply_is_a_clear_error(content):
    with pytest.raises(StepError, match="AI model"):
        llm.parse_json_object(content)


def test_uses_workstation_when_up(net):
    net["answers"][LOCAL.url] = reply('{"day": 16}')
    data, used = llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")
    assert data == {"day": 16} and used.label == "AI Workstation"
    sent = net["sent"][0]
    assert sent["body"]["temperature"] == 0 and sent["body"]["response_format"] == {"type": "json_object"}
    assert sent["body"]["messages"][0] == {"role": "system", "content": "SYS"}
    assert sent["headers"] is None and sent["timeout"] == 120


def test_falls_back_when_workstation_offline(net):
    net["up"] = {"generativelanguage.googleapis.com"}
    net["answers"][CLOUD.url] = reply('{"day": 16}')
    data, used = llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")
    assert used.label == "Gemini" and len(net["sent"]) == 1  # workstation was never sent the log
    assert net["sent"][0]["headers"] == {"Authorization": "Bearer KEY"}
    assert net["sent"][0]["body"]["model"] == "gemini-flash-latest"


def test_falls_back_when_workstation_errors(net):
    net["answers"][LOCAL.url] = HttpError("HTTP 500: model crashed", 500)
    net["answers"][CLOUD.url] = reply('{"day": 16}')
    assert llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")[1].label == "Gemini"


def test_both_down_reports_each(net):
    net["up"] = {"generativelanguage.googleapis.com"}
    net["answers"][CLOUD.url] = HttpError("HTTP 429: quota exceeded", 429)
    with pytest.raises(StepError) as exc:
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")
    assert "AI Workstation: not reachable" in str(exc.value) and "Gemini: rate limit reached" in str(exc.value)


def test_nothing_configured():
    with pytest.raises(StepError, match="No AI model"):
        llm.chat_json_with_fallback([llm.ModelEndpoint("x", "", "m")], "SYS", "log")


def test_reachable_real_socket():
    assert llm.reachable("http://127.0.0.1:1/v1", timeout=0.5) is False
    assert llm.reachable("not a url") is False


CURL = """curl "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent" \\
  -H 'Content-Type: application/json' \\
  -H 'X-goog-api-key: AQ.Ab8-example_KEY.value1234567890' \\
  -X POST -d '{"contents": []}'"""


@pytest.mark.parametrize("pasted", [
    "AQ.Ab8-example_KEY.value1234567890",
    "  'AQ.Ab8-example_KEY.value1234567890'\n",
    CURL,
    "X-goog-api-key: AQ.Ab8-example_KEY.value1234567890",
    "Authorization: Bearer AQ.Ab8-example_KEY.value1234567890",
    "https://generativelanguage.googleapis.com/v1beta/models?key=AQ.Ab8-example_KEY.value1234567890",
])
def test_api_key_extracted_from_whatever_was_pasted(pasted):
    assert llm.extract_api_key(pasted) == "AQ.Ab8-example_KEY.value1234567890"


def test_curl_paste_is_sent_as_bearer(net):
    net["up"] = {"generativelanguage.googleapis.com"}
    net["answers"][CLOUD.url] = reply('{"day": 16}')
    endpoint = llm.ModelEndpoint("Gemini", llm.GEMINI_URL, "gemini-flash-latest", api_key=CURL)
    llm.chat_json_with_fallback([endpoint], "SYS", "log")
    assert net["sent"][0]["headers"] == {"Authorization": "Bearer AQ.Ab8-example_KEY.value1234567890"}


def test_busy_model_is_retried(net, monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    calls = iter([HttpError("HTTP 503: high demand", 503), reply('{"day": 16}')])

    def flaky(url, body, headers=None, timeout=30):
        ans = next(calls)
        if isinstance(ans, Exception):
            raise ans
        return ans

    monkeypatch.setattr(llm, "post_json", flaky)
    assert llm.chat_json(CLOUD, "SYS", "log") == {"day": 16}


def test_gives_up_after_retries(net, monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    net["answers"][CLOUD.url] = HttpError("HTTP 503: high demand", 503)
    with pytest.raises(StepError, match="Gemini: HTTP 503"):
        llm.chat_json(CLOUD, "SYS", "log")
    assert len(net["sent"]) == 3


def test_list_shaped_error_body():
    from taskdeck.shared.http import _error_detail
    body = '[{"error": {"code": 503, "message": "This model is currently experiencing high demand."}}]'
    assert _error_detail(body) == "This model is currently experiencing high demand."


def test_stalled_connection_is_retried_once(net, monkeypatch):
    calls = iter([HttpError("x didn't answer within 30 s", timed_out=True), reply('{"day": 16}')])

    def flaky(url, body, headers=None, timeout=30):
        ans = next(calls)
        if isinstance(ans, Exception):
            raise ans
        return ans

    monkeypatch.setattr(llm, "post_json", flaky)
    assert llm.chat_json(CLOUD, "SYS", "log") == {"day": 16}


def test_two_timeouts_give_up_with_clear_message(net):
    net["answers"][CLOUD.url] = HttpError("generativelanguage.googleapis.com didn't answer within 30 s", timed_out=True)
    with pytest.raises(StepError, match="slow right now"):
        llm.chat_json(CLOUD, "SYS", "log")
    assert len(net["sent"]) == 2  # one retry only: each attempt costs a full timeout


def test_ping_reports_each_outcome(net):
    net["answers"][LOCAL.url] = reply('{"ok": true}')
    assert llm.ping(LOCAL).startswith("✓ AI Workstation: answered in")
    net["up"] = set()
    assert llm.ping(CLOUD) == f"Gemini: not reachable ({llm.GEMINI_URL})"
    assert llm.ping(llm.ModelEndpoint("X", "", "m")) == "X: not set up"


DAILY_QUOTA_BODY = (
    '[{"error": {"code": 429, "message": "You exceeded your current quota", "details": ['
    '{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "77833s"}]}}]'
)


def test_daily_quota_fails_fast_and_next_model_answers(net, monkeypatch):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    lite = llm.ModelEndpoint("Gemini (flash-lite)", llm.GEMINI_URL + "#lite", "gemini-flash-lite-latest", api_key="K")
    net["answers"][CLOUD.url] = HttpError("HTTP 429: quota", 429, body=DAILY_QUOTA_BODY)
    net["answers"][lite.url] = reply('{"day": 16}')
    data, used = llm.chat_json_with_fallback([CLOUD, lite], "SYS", "log")
    assert used.label == "Gemini (flash-lite)" and slept == []  # no pointless retries


def test_daily_quota_message():
    assert llm.retry_after(DAILY_QUOTA_BODY) == 77833
    exc = HttpError("HTTP 429", 429, body=DAILY_QUOTA_BODY)
    assert llm._friendly(exc) == "daily free-tier limit reached (resets in about 22 h)."


def test_short_retry_delay_is_waited_out(net, monkeypatch):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    body = '{"error": {"details": [{"retryDelay": "7s"}]}}'
    calls = iter([HttpError("HTTP 429", 429, body=body), reply('{"day": 16}')])

    def flaky(url, payload, headers=None, timeout=30):
        ans = next(calls)
        if isinstance(ans, Exception):
            raise ans
        return ans

    monkeypatch.setattr(llm, "post_json", flaky)
    assert llm.chat_json(CLOUD, "SYS", "log") == {"day": 16} and slept == [7.0]


def test_stall_moves_on_to_next_model_without_retrying(net):
    lite = llm.ModelEndpoint("Gemini (flash-lite)", llm.GEMINI_URL + "#lite", "gemini-flash-lite-latest", api_key="K")
    net["answers"][CLOUD.url] = HttpError("didn't answer within 30 s", timed_out=True)
    net["answers"][lite.url] = reply('{"day": 16}')
    assert llm.chat_json_with_fallback([CLOUD, lite], "SYS", "log")[1] is lite
    assert [s["url"] for s in net["sent"]] == [CLOUD.url, lite.url]  # CLOUD tried once only


def test_wrong_workstation_key_says_so(net):
    net["answers"][LOCAL.url] = HttpError("HTTP 401: Invalid API Key", 401)
    with pytest.raises(StepError, match="API key is missing or wrong"):
        llm.chat_json_with_fallback([LOCAL], "SYS", "log")


def test_each_model_tried_is_logged_with_why_it_failed(net):
    from taskdeck.shared import http

    logged = []
    net["up"] = {"generativelanguage.googleapis.com"}  # the workstation is down
    net["answers"][CLOUD.url] = reply('{"day": 16}')
    with http.scope(trace=lambda ev, **f: logged.append((ev, f))):
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")
    models = [f for ev, f in logged if ev == "model"]
    assert [(m["model"], m["outcome"]) for m in models] == [("AI Workstation", "not reachable"), ("Gemini", "answered")]
    assert models[0]["host"] == "ws:8080" and models[0]["error"] == "couldn't connect"  # refused at once

    logged.clear()
    net["up"].add("ws")
    net["answers"][LOCAL.url] = reply("not json")
    with http.scope(trace=lambda ev, **f: logged.append((ev, f))):
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log")
    failed = next(f for ev, f in logged if ev == "model")
    assert failed["outcome"] == "failed" and "didn't return any data" in failed["error"]
    assert all("KEY" not in json.dumps(f) for _, f in logged)  # the API key is never logged


import json  # noqa: E402


# ---- the phone loses its connection mid-parse -------------------------------------------------------------

def cut_then_back(net, checks_until_back):
    """The workstation's connection is cut mid-request and Gemini can't be reached; the network returns
    after ``checks_until_back`` looks (None: never)."""
    net["answers"][LOCAL.url] = HttpError("Can't reach ws:8080: [Errno 103] Software caused connection abort")
    net["up"] = {"ws"}
    looks = {"n": 0}

    def reachable(url, timeout=3):
        if "ws" in url and not looks["n"]:
            return True  # the first check: still online when the log was sent
        looks["n"] += 1
        back = checks_until_back is not None and looks["n"] > checks_until_back + 1
        if back:
            net["answers"][LOCAL.url] = reply('{"day": 17}')
        return back
    return reachable


def test_a_lost_connection_is_waited_out_and_the_models_tried_again(net, monkeypatch):
    from taskdeck.shared import http

    monkeypatch.setattr(llm, "reachable", cut_then_back(net, checks_until_back=3))
    said, logged = [], []
    with http.scope(trace=lambda ev, **f: logged.append((ev, f))):
        data, used = llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log", on_wait=said.append)
    assert data == {"day": 17} and used.label == "AI Workstation"
    assert said == ["No connection: waiting up to 5 minutes for it to come back…", ""]
    assert [f["outcome"] for ev, f in logged if ev == "network"] == ["waiting", "back"]


def test_a_connection_that_doesnt_come_back_says_so(net, monkeypatch):
    monkeypatch.setattr(llm, "reachable", cut_then_back(net, checks_until_back=None))
    with pytest.raises(StepError) as exc:
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log", network_wait=20)
    assert str(exc.value).startswith("The phone lost its connection and it didn't come back within 20 seconds.")
    assert "Errno 103" in str(exc.value)


def test_cancel_stops_the_wait(net, monkeypatch):
    from taskdeck.core import Cancelled

    monkeypatch.setattr(llm, "reachable", cut_then_back(net, checks_until_back=None))

    def cancelled():
        raise Cancelled()
    with pytest.raises(Cancelled):
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log", cancelled=cancelled)


def test_a_model_that_answers_with_an_error_isnt_a_lost_connection(net):
    net["up"] = {"generativelanguage.googleapis.com"}  # workstation down, but Gemini answered: online
    net["answers"][CLOUD.url] = HttpError("HTTP 429: quota exceeded", 429)
    said = []
    with pytest.raises(StepError, match="Couldn't parse the log"):
        llm.chat_json_with_fallback([LOCAL, CLOUD], "SYS", "log", on_wait=said.append)
    assert said == []
