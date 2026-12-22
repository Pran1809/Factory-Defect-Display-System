"""Long TAFE remarks (18/12/2026, notification 6000309320): TAFE's "defect text" was a store remark full of
invoice, vehicle and LR numbers, and the real defect was one line at the end. The AI may now reduce such a text to
the defect itself (paperwork numbers left out), but it must keep every measurement, tolerance and thread size, and
it may never add a number. Short texts keep the strict rule: every number exactly as TAFE wrote it."""
import json

import pytest

STORE_REMARK = (
    "Refer Store notification No - 27000032039ESBR24569/1816a04101 BARE MATERIALVehicle no :-TN13Ak 1734Transporter "
    ":-UDDHAVASupplier :-DS1615 Sridurga engg worksInvoice no :-14857,14858/26-27 dated 31.05.2026Lr no :-D-C41495 "
    "dated 31.10.2026Part no :-1816A04101 suction pipeInvoice qty :-50+50=100 nosRemarks, Above mention the part no "
    ":-1816a04101 suction pipe inv made50+50=100 nos received also 50+50=100 nos but received in barecondition "
    "without painting ,its a supplier fault")


@pytest.fixture
def ai(fake_anthropic, admin):
    fake, _ = fake_anthropic
    fake.mode = "ok"
    yield fake
    fake.reply = ""


def tidy(text):
    from app.services.ai_assist import tidy_defect
    return tidy_defect(text, "PIPE ASSY.SUCTION", "1816A04101", "Assembly Rejection - Line (A1)")


def test_a_long_store_remark_becomes_the_defect_alone(ai):
    ai.reply = json.dumps({"defect": "Suction pipe received bare, without painting.",
                           "impact": "Unpainted pipes rust on the tractor.", "category": "Paint"})
    r = tidy(STORE_REMARK)
    assert r.used_ai and r.description == "Suction pipe received bare, without painting. Unpainted pipes rust on the tractor."
    assert any("left out paperwork" in w for w in r.warnings)
    sent = ai.requests[-1]["body"]
    assert "Long TAFE texts" in sent["system"] and STORE_REMARK in sent["messages"][0]["content"]


def test_a_long_text_must_still_keep_its_measurements(ai):
    text = STORE_REMARK + " and the bend angle was 5° off, height 11.8 mm"
    ai.reply = json.dumps({"defect": "Pipe received bare, without painting; bend angle off.", "category": "Paint"})
    r = tidy(text)
    assert not r.used_ai and r.description == text                      # 5 and 11.8 dropped: TAFE text kept
    assert any("11.8" in w or "5" in w for w in r.warnings)
    ai.reply = json.dumps({"defect": "Pipe received bare; bend angle 5° off, height 11.8 mm.", "category": "Paint"})
    assert tidy(text).used_ai                                            # kept: accepted


def test_a_long_text_may_never_get_a_new_number(ai):
    ai.reply = json.dumps({"defect": "120 suction pipes received bare, without painting.", "category": "Paint"})
    r = tidy(STORE_REMARK)
    assert not r.used_ai and r.description == STORE_REMARK               # 120 is not in TAFE's text


def test_short_texts_keep_the_strict_rule(ai):
    ai.reply = json.dumps({"defect": "Height setting not ok.", "category": "Dimension"})
    r = tidy("Height 11.8 mm, setting not ok")
    assert not r.used_ai and r.description == "Height 11.8 mm, setting not ok"
    ai.reply = json.dumps({"defect": "Adaptor nut not tight; 3 of 20 pipes.", "category": "Assembly"})
    assert not tidy("Adaptor nut not tight, 3 of 25 pipes").used_ai       # a changed count is still refused


def test_measurement_rule():
    from app.services.ai_assist import must_keep
    assert must_keep("Height 11.8 mm, setting not ok") == ["11.8"]
    assert must_keep("bend 5° off and 3 % ovality, torque 25 Nm") == ["5", "3", "25"]
    assert must_keep("thread M16x1.5 damaged, tol +/-0.2") == ["16", "1.5", "0.2"]
    assert must_keep("Invoice no :-14857,14858/26-27 dated 31.05.2026 50+50=100 nos, Vehicle TN13Ak 1734") == []
