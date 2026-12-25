"""The hourly refresh's commit body carries only what the run changed.

The vanished-host set and the sampled host classifications stay in the
run's stdout report. A committing run records both in the state file beside
the pricing document (src/pricing_notices.json, which carries the notice
baseline), so a change shows as a diff of that file.

The sampled case drives the log harness in
tests/test_provider_rate_log_refresh, whose payload samples its host.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.refresh_fixture_builders import _endpoint
from tests.test_provider_rate_refresh import (Run, _move_openinference, _two_global_novitas, GLM, NEWCOMER, NOW, V41, refresh)
from tests.vendor_rate_refresh_helpers import vendor as vendor_refresh
from tests.test_provider_rate_log_refresh import (MODEL, HOST, RATE_A, RATE_B, RATE_C, _run)

_STATE_KEYS = ["delisted", "notices", "sampled", "vanished"]
_STANDING_PREFIXES = ("  vanished  ", "  sampled   ")


def _standing_lines(report: str) -> list[str]:
    return [line for line in report.splitlines() if line.startswith(_STANDING_PREFIXES)]


def _state_only_headers(report: str) -> list[str]:
    """Model headers over nothing BUT standing lines, which the commit body must not carry."""
    lines, headers = report.splitlines(), []
    for index, line in enumerate(lines):
        if index == 0 or line.startswith(" ") or not line.endswith(")"):
            continue
        section = []
        for follow in lines[index + 1:]:
            if not follow.startswith(" "):
                break
            section.append(follow)
        if section and all(f.startswith(_STANDING_PREFIXES) for f in section):
            headers.append(line)
    return headers


def _vanished_run(tmp_path, capsys) -> tuple[Run, str, str]:
    """A committing run that moves OpenInference and loses Cloudflare."""
    run = Run(tmp_path)
    _move_openinference(run)
    run.endpoints(GLM)[:] = [e for e in run.endpoints(GLM) if e["provider_name"] != "Cloudflare"]
    rc, out, _ = run(capsys)
    assert rc == 0
    return run, out, run.commit_msg.read_text(encoding="utf-8")


def test_the_commit_body_drops_the_standing_blocks_the_report_keeps(tmp_path, capsys):
    run, out, message = _vanished_run(tmp_path, capsys)
    standing = _standing_lines(out)
    assert any("Cloudflare" in line for line in standing), out

    _, _, body = message.partition("\n\n")
    assert (empty_headers := _state_only_headers(out)), f"the fixture must produce state-only sections: {out}"
    for line in standing + empty_headers:
        assert line not in body
    assert f"{GLM} ({run.doc()['openrouter']['models'][GLM]['id']})" in body
    assert re.search(r"changed\s+OpenInference", body), body


def test_a_committing_run_records_the_standing_state(tmp_path, capsys):
    _vanished_run(tmp_path, capsys)
    state = json.loads((tmp_path / "pricing_notices.json").read_text(encoding="utf-8"))
    assert list(state) == _STATE_KEYS
    assert "Cloudflare" in state["vanished"][GLM]
    assert all(isinstance(hosts, list) for hosts in state["vanished"].values())
    assert all(isinstance(classifications, dict) for classifications in state["sampled"].values())
    assert all(isinstance(reason, str) for classifications in state["sampled"].values() for reason in classifications.values())


def test_the_sampled_block_leaves_the_commit_body_and_is_recorded(tmp_path, capsys):
    states = [("2030-12-31T23:00:00Z", RATE_A), ("2031-01-01T00:10:00Z", RATE_B)]
    commit_msg = tmp_path / "commit-msg.txt"

    rc, out, err, pricing_path, _ = _run(tmp_path, capsys, history=states, endpoint_rates=RATE_C, commit_msg=commit_msg)
    assert rc == 0 and not err

    sampled = _standing_lines(out)
    assert any(line.startswith("  sampled   ") for line in sampled), out
    message = commit_msg.read_text(encoding="utf-8")
    for line in sampled:
        assert line not in message
    assert "  sampled   " not in message
    assert re.search(rf"changed\s+{re.escape(HOST)}", message), message

    state = json.loads(pricing_path.with_name("pricing_notices.json").read_text(encoding="utf-8"))
    # The recorded classification is the display literal stdout printed.
    assert state["sampled"][MODEL][HOST] in out
    assert state["sampled"] == {MODEL: {HOST: "no matching log state"}}
    assert state["vanished"] == {}


def test_the_commit_message_names_the_counts_and_carries_the_report(tmp_path, capsys):
    run = Run(tmp_path)
    _move_openinference(run)
    run.endpoints(GLM).append(_endpoint("Newcomer", NEWCOMER))
    rc, out, _ = run(capsys)
    assert rc == 0
    message = run.commit_msg.read_text(encoding="utf-8")
    subject, _, body = message.partition("\n\n")
    assert subject == "chore(data): Refresh OpenRouter provider rates: 1 changed, 1 new"
    # The body is the run's report minus the standing blocks.
    assert "OpenRouter provider rates, detected" in body
    assert re.search(r"changed\s+OpenInference", body)
    assert re.search(r"new\s+Newcomer", body)
    for line in _standing_lines(out):
        assert line not in body
    assert "Co-Authored-By" not in message


_UNSERVED = "OpenRouter lists it, but no endpoint serves it; "
_TAG = "tag 'odd/zz' names neither a known region nor a quantization: deepseek-v4-1-flash via Alibaba, deepseek-v4-flash-0731 via Sail Research"
_ALPHA = [f"openai/alpha: {_UNSERVED}skipped", "openai/alpha: vendor endpoints disagree on context_length; tracked entry left untouched", f"openai/beta: {_UNSERVED}skipped"]
_KEPT = [f"{_UNSERVED}rows kept, not refreshed: claude-opus-5-5 (anthropic/claude-opus-5.5), stealth/space-bunny-alpha (stealth/space-bunny-alpha)",
         f"{_UNSERVED}skipped: openai/alpha, openai/beta", _ALPHA[1], _TAG]


_NAMED = ["listed-pricing log disagrees with the listing for deepseek-v4-1-flash via Alibaba; the host was sampled",
          "deepseek-v4-1-flash-0731 via Sail Research: stale", "x-deepseek-v4-1-flash via Wafer: stale", "glm-5-3-flash: stale", "openai/beta via Wafer: stale",
          "glm-5-3-flash via Novita: recorded", "glm-5-3-flash via Cloudflare: recorded", "glm-5-3-flash via Novitas: stale",
          "listed-pricing log disagrees with the listing for glm-5-3-flash via Novita; the host was sampled", "glm-5-3-flash via Novita (endpoint 1): recorded",
          "deepseek-v4-flash-0731 via Novita: stale"]
_LEFT = ["glm-5-3-flash via Novita (endpoint 9): an older refusal; the host was left untouched",
         "glm-5-3-flash via Novita: the stored newest entry is dated 2100-01-01T00:00:00Z, not before the detection instant; the host was left untouched"]
_V41_SAMPLED = {"Alibaba": "endpoint schedule", "BaseTen": "cheapest resolution", "DeepSeek": "endpoint schedule"}


def _failing(run: Run, unread, cut):
    def fetch(model_id="catalog"):
        if model_id in unread:
            raise type(cut)(f"{model_id}: {cut}")
        return json.loads(json.dumps(run.payloads[model_id]))
    return fetch


@pytest.mark.parametrize("cut", [OSError("connection refused"), ConnectionRefusedError("catalog refused"),
                                 refresh.refresh_pricelog.refresh_fetch_deadline.FetchDeadlineError("fetch deadline expired")], ids=["refused", "catalog", "deferred"])
def test_a_model_the_run_did_not_read_keeps_its_recorded_state(tmp_path, capsys, cut):
    run, refused = Run(tmp_path), not isinstance(cut, TimeoutError)
    unread, novita = [run.doc()["openrouter"]["models"][key]["id"] for key in (V41, "claude-opus-5-5")], json.dumps(run.endpoint(GLM, "Novita"))
    extra = [f"vendor catalog walk skipped: the catalog is unreadable (catalog: {cut})"] if isinstance(cut, ConnectionRefusedError) else [] if refused else [
        "glm-5-3-flash via Novita (endpoint 4): the band does not restate input and output: not modelled; the host was left untouched"]
    run.empty("stealth/space-bunny-alpha")
    run.endpoints(V41)[:] = [e for e in run.endpoints(V41) if e["provider_name"] != "Novita"]
    run.endpoint(V41, "Alibaba")["tag"] = run.endpoint("deepseek-v4-flash-0731", "Sail Research")["tag"] = "odd/zz"
    wafer, rcs, states, reported = run.endpoint(GLM, "Wafer"), [], [], []
    for hour in range(3):
        _move_openinference(run)
        run.empty("claude-opus-5-5", None if refused and hour == 1 else True)
        run.endpoint(GLM, "Cloudflare")["tag"] = "" if hour else "odd/zz"
        run.endpoints(GLM)[:] = [e for e in run.endpoints(GLM) if e is not wafer and e["provider_name"] != "Novita"] + [wafer] * bool(hour) + [json.loads(novita)]
        if refused and hour == 1:
            _two_global_novitas(run)
        elif hour == 1:
            run.endpoint(GLM, "Novita")["pricing"]["overrides"] = [{"min_prompt_tokens": n} for n in (1, 2)]

        def vendor(doc, _models, fetch, hour=hour):
            if hour == 1 and (isinstance(cut, ConnectionRefusedError) or not refused):
                return refresh.refresh_vendor_rates.vendor_pass(doc, _failing(run, {"catalog"}, cut), fetch)
            return vendor_refresh.VendorOutcome(**[{"notices": _ALPHA}, {"unread": ["openai/alpha"], "notices": _ALPHA[2:]}][hour % 2])
        ran = run(capsys, now=NOW.replace(hour=hour), vendor=vendor, fetch=_failing(run, unread[:1 + (not refused)] if hour == 1 else (), cut))
        rcs.append((ran[0], ["Vendor tracked table, detected" in text for text in (ran[1], run.commit_msg.read_text(encoding="utf-8"))]))
        states.append(json.loads((tmp_path / "pricing_notices.json").read_text(encoding="utf-8")))
        reported += [[line for block in text.split("notices:\n")[1:] for line in block.split("\n\n")[0].splitlines()]
                     for text in (ran[1], run.commit_msg.read_text(encoding="utf-8"))] * (hour == 1)
        if not hour:
            (tmp_path / "pricing_notices.json").write_text(json.dumps({**states[0], "notices": states[0]["notices"] + _NAMED + _LEFT[refused:]}), encoding="utf-8", newline="\n")
    assert (rcs, reported) == ([(0, [True] * 2), (int(refused), [isinstance(cut, ConnectionRefusedError)] * 2), (0, [False] * 2)], [[f"  {_TAG}", *(f"  {line}" for line in extra)]] * 2)
    assert [state["notices"] for state in states] == [[*_KEPT[:3], f"{_TAG}, glm-5-3-flash via Cloudflare"], sorted(_KEPT + _NAMED[:1] + extra + [_NAMED[i] for i in (5, 8, 9)] + _LEFT[1:]), _KEPT]
    assert [(state["sampled"].get(V41), state["sampled"][GLM]["Cloudflare"], state["sampled"][GLM].get("Novita"), state["vanished"]) for state in states] == [
        (_V41_SAMPLED, "log series count mismatch", "log series count mismatch", {GLM: ["Wafer"], V41: ["Novita"]})] + [
        (_V41_SAMPLED, "provider tag shared", "log series count mismatch", {V41: ["Novita"]})] * 2
    assert not [name for name in (V41, "claude-opus-5-5", "stealth", "openai/") if name in run.commit_msg.read_text(encoding="utf-8")]


def test_an_unread_models_carried_entries_follow_a_vendor_rename(tmp_path, capsys):
    run, path = Run(tmp_path), tmp_path / "pricing_notices.json"
    run.endpoints(V41)[:] = [e for e in run.endpoints(V41) if e["provider_name"] != "Novita"]
    for hour in range(2):
        _move_openinference(run)
        outcome, cut = vendor_refresh.VendorOutcome(renames={V41: "v41-renamed", GLM: "glm-renamed"} if hour else {}), set()
        if hour:
            cut, _ = {run.doc()["openrouter"]["models"][V41]["id"]}, _two_global_novitas(run)
        run(capsys, now=NOW.replace(hour=hour), vendor=lambda *_, o=outcome: o, fetch=_failing(run, cut, OSError("connection refused")))
    state = json.loads(path.read_text(encoding="utf-8"))
    assert (state["sampled"].get("v41-renamed"), state["sampled"]["glm-renamed"].get("Novita"), {V41, GLM} & set(state["sampled"]), state["vanished"]) == (
        _V41_SAMPLED, "log series count mismatch", set(), {"v41-renamed": ["Novita"]})


_OLD_V41 = f"deepseek/{V41}"


def _prefix_v41(doc):
    for table in (doc["openrouter"]["models"], doc["providers"]):
        table[_OLD_V41] = table.pop(V41)


def _rename_notices(v41, stealth, tagged, logged):
    return [f"{_UNSERVED}rows kept, not refreshed: {stealth} (stealth/space-bunny-alpha)",
            *[f"listed-pricing log unavailable for {v41}: no log; its hosts were sampled"] * logged, f"{_TAG.partition(': ')[0]}: {tagged}"]


@pytest.mark.parametrize("unread", ["none", "models", "host"])
def test_a_renamed_models_notices_follow_it_and_are_not_announced_again(tmp_path, capsys, unread):
    """The second run rekeys two models, reading both, neither, or all but one host; the third reads them under their new keys."""
    run, recorded, announced = Run(tmp_path), [], []
    stealth_id, v41_id = run.empty("stealth/space-bunny-alpha"), run.doc()["openrouter"]["models"][V41]["id"]
    alibaba = run.endpoint(V41, "Alibaba")
    alibaba["tag"] = run.endpoint("deepseek-v4-flash-0731", "Sail Research")["tag"] = "odd/zz"

    def fetch_log(slug):
        if slug == v41_id and unread != "models":  # an unread model's log notice is not carried
            raise OSError("no log")
        return {"data": {"series": []}}
    run.edit(_prefix_v41)
    for hour in range(3):
        _move_openinference(run)
        if hour == 1:
            run.edit(lambda doc: doc["openrouter"]["vendor"]["prefixes"].extend(["deepseek", "stealth"]))
        alibaba["context_length"] = 0 if (hour, unread) == (1, "host") else 131072
        rc, out, _ = run(capsys, now=NOW.replace(hour=hour), vendor=refresh.refresh_vendor_rates.vendor_pass, fetch_log=fetch_log,
                         fetch=_failing(run, {stealth_id, v41_id} if (hour, unread) == (1, "models") else (), OSError("connection refused")))
        assert rc == (hour == 1 and unread != "none")
        recorded.append(json.loads((tmp_path / "pricing_notices.json").read_text(encoding="utf-8"))["notices"])
        announced.append(["notices:" in text for text in (out, run.commit_msg.read_text(encoding="utf-8"))])
    before = _rename_notices(_OLD_V41, "stealth/space-bunny-alpha", f"deepseek-v4-flash-0731 via Sail Research, {_OLD_V41} via Alibaba", unread != "models")
    assert recorded == [before, *[_rename_notices(V41, "space-bunny-alpha", _TAG.partition(": ")[2], unread != "models")] * 2]
    assert announced == [[True] * 2, *[[False] * 2] * 2]


@pytest.mark.parametrize("recorded", [{"sampled": {V41: ["Alibaba"]}, "vanished": {V41: {"Novita": "x"}}},
                                      {"sampled": {V41: {"Alibaba": 1}}, "vanished": {V41: [1]}}, {"sampled": [], "vanished": "x"}])
def test_an_unread_models_malformed_recorded_entry_carries_nothing(tmp_path, capsys, recorded):
    run, path = Run(tmp_path), tmp_path / "pricing_notices.json"
    path.write_text(json.dumps(recorded), encoding="utf-8", newline="\n")
    _move_openinference(run)
    assert run(capsys, fetch=_failing(run, {run.doc()["openrouter"]["models"][V41]["id"]}, OSError("connection refused")))[0] == 1
    state = json.loads(path.read_text(encoding="utf-8"))
    assert (V41 in state["sampled"], state["vanished"]) == (False, {})
