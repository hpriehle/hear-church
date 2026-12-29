"""hearchurch.com/start and /account in a real browser (Playwright, Chromium) against a hub on a local port: sign-up
with every field, address search + pin drag, the e-mailed code, /account with the trial line, sign out, sign in by
code, the Mac's sign-in routes, wrong/expired codes and the limits. Desktop and iPhone-size.
Photon is faked; map tiles go to OSM (the test checks they carry a Referer, which OSM's tile policy requires).
Not a project dependency: run with `uv run --with playwright pytest tests/test_start_signin_browser.py`.
HC_SCREENS=1 writes the screenshots to docs/screens/start-signin/.
The header (Sign in / Get started, or Account when signed in) is checked on /start, /account and, once the site is
built (`cd site && npm run build`), on the site's /pricing."""
import json
import os
import re
from pathlib import Path

import httpx
import pytest
import stripe

pw = pytest.importorskip("playwright.sync_api")

from test_accounts import FakeResend  # noqa: E402
from test_cards_codes import DETACHED, new_code, save_card  # noqa: E402
from test_hear import client, hear, server  # noqa: E402,F401  (fixtures)
from test_stripe import keys  # noqa: E402,F401  (fixture)
from test_web_account import fake  # noqa: E402,F401  (fixture)

PHOTON = {"features": [{"geometry": {"coordinates": [-93.4555, 45.0725]},
                        "properties": {"housenumber": "1", "street": "Main Street", "city": "Maple Grove",
                                       "state": "Minnesota", "postcode": "55369", "country": "United States"}}]}
VIEWPORTS = {"desktop": {"viewport": {"width": 1280, "height": 900}},
             "iphone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3, "is_mobile": True,
                        "has_touch": True}}
EMAIL = "bishop@example.org"
SITE_PAGE = Path(__file__).resolve().parent.parent / "site/dist/pricing.html"


def code6(pg, resend, n):
    """The 6-digit code of the e-mail after the first n (it goes out in a background task)."""
    for _ in range(100):
        if len(resend.sent) > n:
            return re.search(r"\n    (\d{6})\n", resend.sent[n][2]).group(1)
        pg.wait_for_timeout(50)
    raise AssertionError("no code e-mail")


@pytest.mark.free_trial
@pytest.mark.parametrize("size", VIEWPORTS)
def test_start_then_account_then_sign_in_again(size, hear, server, tmp_path):  # noqa: F811
    resend = hear.resend = FakeResend()
    base = f"http://localhost:{server}"   # Chromium keeps Secure cookies on http://localhost
    out = Path("docs/screens/start-signin") if os.environ.get("HC_SCREENS") else tmp_path
    out.mkdir(parents=True, exist_ok=True)
    tile_referers = []

    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(**VIEWPORTS[size])
        ctx.route("https://photon.komoot.io/**", lambda r: r.fulfill(json=PHOTON))
        ctx.route("https://tile.openstreetmap.org/**",
                  lambda r: (tile_referers.append(r.request.headers.get("referer")), r.continue_()))
        if SITE_PAGE.exists():   # the site's pages come from the Cloudflare Worker; the same origin as the hub
            ctx.route(base + "/pricing", lambda r: r.fulfill(path=SITE_PAGE, content_type="text/html"))
        pg = ctx.new_page()
        n = iter(range(1, 100))

        def header(signed_in):
            """Every header: "Sign in" + "Get started" signed out, only "Account" (to /account) signed in."""
            for path in ["/start", "/account"] + (["/pricing"] if SITE_PAGE.exists() else []):
                pg.goto(base + path, wait_until="networkidle")
                links = pg.locator(".top nav a")
                texts = [t.strip() for t in links.all_inner_texts()]
                if signed_in:
                    assert texts[-1] == "Account" and "Sign in" not in texts and "Get started" not in texts, (path, texts)
                    assert links.last.get_attribute("href") == "/account"
                else:
                    assert texts[-2:] == ["Sign in", "Get started"], (path, texts)

        def shot(name):
            pg.wait_for_timeout(300)
            pg.screenshot(path=str(out / f"{size}-{next(n):02d}-{name}.png"), full_page=True)

        def msg(sel):
            pg.locator(sel).wait_for(state="visible")
            return pg.locator(sel).inner_text()

        header(signed_in=False)

        # ---- /start: the form's own checks first
        pg.goto(base + "/start")
        shot("start-empty")
        pg.click("#continue")
        assert msg("#form-msg") == "Choose your church."
        pg.select_option("#church", value="other")
        pg.click("#continue")
        assert pg.inner_text("#form-msg") == "Enter the name of your church."
        pg.select_option("#church", label="The Church of Jesus Christ of Latter-day Saints")
        pg.click("#continue")
        assert pg.inner_text("#form-msg") == "Enter the congregation's name."
        pg.fill("#name", "Maple Grove Ward")
        pg.fill("#stake", "Maple Stake")
        pg.click("#continue")
        assert pg.inner_text("#form-msg") == "Enter your e-mail address."
        pg.fill("#email", EMAIL)
        pg.click("#add-email")
        pg.fill("input.more", "not-an-email")
        pg.click("#continue")
        assert pg.inner_text("#form-msg") == '"not-an-email" isn\'t an e-mail address.'
        pg.hover("#continue")   # the gold button stays gold under the pointer (and after a tap on a phone)
        assert "gradient" in pg.eval_on_selector("#continue", "e => getComputedStyle(e).backgroundImage")
        shot("start-validation")
        pg.fill("input.more", "clerk@example.org")
        pg.click(".add-time")
        pg.locator("#times-box select").nth(1).select_option("wed")
        pg.locator("#times-box input[type=time]").nth(1).fill("19:00")
        pg.fill("#promo", "NOPE-NOPE")
        pg.click("#check-promo")
        assert msg("#promo-msg")
        pg.fill("#promo", "")

        # ---- address search, then drag the pin
        pg.fill("#address", "1 Main St Maple")
        pg.locator("#address-suggestions li").first.click()
        assert pg.input_value("#address") == "1 Main Street, Maple Grove, Minnesota, 55369, United States"
        pin = pg.locator(".leaflet-marker-icon")
        pin.wait_for()
        pg.wait_for_timeout(800)   # the zoom to the street
        box = pin.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        pg.mouse.move(x, y)
        pg.mouse.down()
        pg.mouse.move(x + 40, y + 30, steps=8)
        pg.mouse.up()
        assert any(tile_referers) and all(r and r.startswith(base) for r in tile_referers), tile_referers
        shot("start-filled")

        # ---- the e-mailed code: a wrong one, then the right one
        pg.click("#continue")
        pg.locator("#code-view").wait_for(state="visible")
        assert pg.inner_text("#code-email") == EMAIL
        shot("start-code")
        pg.fill("#email-code", "12")
        pg.click("#create")
        assert msg("#code-msg") == "Enter the 6 digits from the e-mail."
        right = code6(pg, resend, 0)
        pg.fill("#email-code", "000000" if right != "000000" else "111111")
        pg.click("#create")
        pg.wait_for_function("document.querySelector('#code-msg').textContent.length > 0 && "
                             "!document.querySelector('#code-msg').textContent.startsWith('Enter the 6')")
        shot("start-wrong-code")
        pg.fill("#email-code", right)
        pg.click("#create")
        pg.wait_for_url("**/start/done")
        pg.locator("#done-view").wait_for(state="visible")
        assert pg.inner_text("#done-email") == EMAIL
        shot("start-done")
        header(signed_in=True)

        cong = hear.db.by_slug("maple-grove-ward")
        assert cong["lat"] < 45.0725 and cong["lng"] > -93.4555   # dragged down and right from the search result
        assert cong["stake"] == "Maple Stake" and cong["address"].startswith("1 Main Street")
        assert cong["meeting_times"] == [{"day": "sun", "time": "10:00"}, {"day": "wed", "time": "19:00"}]
        assert sorted(e["email"] for e in hear.db.emails(cong["id"])) == ["bishop@example.org", "clerk@example.org"]

        # ---- the Mac's sign-in with the same account: "Email me a code" → /api/hc/pair
        with httpx.Client(base_url=f"http://127.0.0.1:{server}") as mac:
            assert mac.post("/api/hc/email-code", json={"email": EMAIL}).status_code == 200
            bad = mac.post("/api/hc/pair", json={"code": "AAAA-AAAA", "device_name": "Chapel Mac"})
            assert bad.status_code == 403, bad.text
            code = re.search(r"\n    ([A-Z0-9]{4}-[A-Z0-9]{4})\n", resend.sent[-1][2]).group(1)
            r = mac.post("/api/hc/pair", json={"code": code, "device_name": "Chapel Mac"})
            assert r.status_code == 200 and r.json()["slug"] == "maple-grove-ward", r.text
            again = mac.post("/api/hc/pair", json={"code": code, "device_name": "Chapel Mac"})   # used up
            assert again.status_code == 403
            (out / f"{size}-mac-api.json").write_text(json.dumps(
                {"wrong_code": bad.json(), "pair": {k: v for k, v in r.json().items() if k != "device_token"},
                 "reused_code": again.json()}, indent=2))
        hear.limits["email_code_addr"].hits.clear()   # an hour later: the 3 codes an hour per address

        # ---- /account: the trial line, then sign out
        pg.goto(base + "/account")
        pg.locator("#app-view").wait_for(state="visible")
        pg.wait_for_function("document.querySelector('#ov-message').textContent.length > 0")
        assert pg.inner_text("#ov-message").startswith("Free trial:")
        assert not pg.is_visible("#ov-free-stat")   # the monthly free hour only after the trial
        shot("account")
        pg.click("#logout")
        pg.locator("#login-view").wait_for(state="visible")
        shot("signed-out")
        header(signed_in=False)
        pg.goto(base + "/account")

        # ---- sign in again with "Send me a code": an expired code, a wrong one, then the right one
        pg.fill("#email", EMAIL)
        sent = len(resend.sent)
        pg.click("#send")
        pg.locator("#login-code").wait_for(state="visible")
        shot("signin-code")
        right = code6(pg, resend, sent)
        hear.db._x("UPDATE web_codes SET expires_at = 0 WHERE purpose = 'login'")
        pg.fill("#code", right)
        pg.click("#verify")
        expired = msg("#login-msg")
        shot("signin-expired")
        pg.click("#other-email")
        pg.fill("#email", EMAIL)
        sent = len(resend.sent)
        pg.click("#send")
        pg.locator("#login-code").wait_for(state="visible")
        right = code6(pg, resend, sent)
        pg.fill("#code", "000000" if right != "000000" else "111111")
        pg.click("#verify")
        pg.locator("#login-msg").wait_for(state="visible")
        wrong = pg.inner_text("#login-msg")
        pg.fill("#code", right)
        pg.click("#verify")
        pg.locator("#app-view").wait_for(state="visible")
        shot("signed-in-again")

        # ---- the limits: a fourth code request for the address in an hour is refused, and says so
        pg.click("#logout")
        pg.locator("#login-view").wait_for(state="visible")
        pg.fill("#email", EMAIL)
        pg.click("#send")
        pg.locator("#login-code").wait_for(state="visible")
        pg.click("#other-email")
        pg.click("#send")
        limited = msg("#login-msg")
        shot("signin-rate-limited")
        ctx.close()
        b.close()

    assert expired == wrong, (expired, wrong)   # the same answer: no telling what was wrong
    assert limited == "Too many codes asked for. Use the last code we sent, or try again in an hour.", limited


@pytest.fixture
def page(request, hear, fake):  # noqa: F811
    """A page of the size in the test's `size`, with a saved card possible (Stripe faked) and no outside requests."""
    hear.resend = FakeResend()
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(**VIEWPORTS[request.getfixturevalue("size")])
        ctx.route("https://**", lambda r: r.abort())
        ctx.route("https://checkout.stripe.com/**", lambda r: r.fulfill(body="card page"))
        yield ctx.new_page()
        b.close()


def fill_start(pg, base, email):
    pg.goto(base + "/start")
    pg.select_option("#church", label="Catholic")
    pg.fill("#name", "St. Anne")
    pg.fill("#email", email)


def finish_start(pg, hear):  # noqa: F811
    pg.click("#continue")
    pg.locator("#code-view").wait_for(state="visible")
    pg.fill("#email-code", code6(pg, hear.resend, 0))
    pg.click("#create")


@pytest.mark.parametrize("size", VIEWPORTS)
def test_start_code_message_and_card_box_follow_the_field(size, page, hear, client, server):  # noqa: F811
    pg, expect = page, pw.expect
    own = new_code(client, type="own_key")["code"]
    promo_msg, card, form_msg = pg.locator("#promo-msg"), pg.locator("#card-box"), pg.locator("#form-msg")
    pg.goto(f"http://localhost:{server}/start")

    for new in ("NOPE-NOPA", ""):   # editing and emptying both clear the message
        pg.fill("#promo", "NOPE-NOPE")
        pg.click("#check-promo")
        expect(promo_msg).to_have_text("That code isn't valid.")
        pg.fill("#promo", new)
        assert not promo_msg.is_visible()

    for new in (own[:-1], ""):   # and bring the card box back after an own-key code
        pg.fill("#promo", own)
        pg.click("#check-promo")
        expect(promo_msg).to_contain_text("uses its own translation key")
        assert not card.is_visible()
        pg.fill("#promo", new)
        assert card.is_visible() and not promo_msg.is_visible()

    # ---- slow replies: held here until the field has changed
    held = []
    pg.route("**/api/hc/codes/check", lambda r: held.append(r))
    pg.route("**/api/hc/web/signup-code", lambda r: held.append(r))

    def late(code, new, button="#check-promo", path="codes/check"):
        pg.fill("#promo", code)
        pg.click(button)
        for _ in range(100):
            if held:
                break
            pg.wait_for_timeout(50)
        pg.fill("#promo", new)
        with pg.expect_response("**/api/hc/" + path) as r:
            held.pop().continue_()
        r.value.finished()
        pg.wait_for_timeout(200)   # the page's own handling of the reply
        return r.value.status

    for new in ("OTHER-ONE", ""):
        assert late(own, new) == 200
        assert card.is_visible() and not promo_msg.is_visible()
        assert late("NOPE-NOPE", new) == 403
        assert card.is_visible() and not promo_msg.is_visible()
    assert late(own, own) == 200   # slow, but still the code in the field
    assert promo_msg.is_visible() and not card.is_visible()

    pg.select_option("#church", label="Catholic")
    pg.fill("#name", "St. Anne")
    pg.fill("#email", EMAIL)

    def dropped():   # still on the form, no message, Continue ready for what is in the field now
        assert pg.is_visible("#form-view") and pg.is_enabled("#continue") and card.is_visible()
        assert not form_msg.is_visible() and not promo_msg.is_visible()

    for code, status in (("NOPE-NOPE", 403), (own, 200)):
        for new in ("OTHER-ONE", ""):
            assert late(code, new, "#continue") == status
            dropped()
    assert not held and not hear.resend.sent   # no e-mail was asked for

    # ---- the same while the e-mail request is on its way, answered well or badly
    assert late("", own, "#continue", "web/signup-code") == 200
    dropped()
    hear.resend.configured = lambda: False   # the hub can't send e-mail
    assert late("", own, "#continue", "web/signup-code") >= 400
    dropped()
    del hear.resend.configured

    # ---- the next press signs up with the emptied field, not the removed code
    pg.unroute("**/api/hc/codes/check")
    pg.unroute("**/api/hc/web/signup-code")
    pg.fill("#promo", "")
    pg.click("#continue")
    pg.locator("#code-view").wait_for(state="visible")
    pg.fill("#email-code", code6(pg, hear.resend, 1))
    pg.click("#create")
    pg.wait_for_url("**/start/done")
    assert hear.db.by_slug("st-anne")["billing"] == "credits"


@pytest.mark.parametrize("with_card", [False, True], ids=["no-card", "card"])
@pytest.mark.parametrize("size", VIEWPORTS)
def test_start_stops_on_a_bad_code_and_signs_up_without_one(size, with_card, page, hear, client, server):  # noqa: F811
    pg = page
    own = new_code(client, type="own_key")["code"]
    fill_start(pg, f"http://localhost:{server}", EMAIL)
    pg.fill("#promo", "NOPE-NOPE")
    pg.click("#continue")
    pw.expect(pg.locator("#form-msg")).to_have_text("Check the code, or leave it empty.")
    assert pg.inner_text("#promo-msg") == "That code isn't valid."
    assert pg.is_visible("#form-view") and not hear.resend.sent
    pg.fill("#promo", own)
    assert not pg.is_visible("#form-msg") and not pg.is_visible("#promo-msg")
    pg.click("#check-promo")
    pg.locator("#card-box").wait_for(state="hidden")
    pg.fill("#promo", "")
    if with_card:
        pg.check("#add-card")
    finish_start(pg, hear)
    pg.wait_for_url("https://checkout.stripe.com/**" if with_card else "**/start/done")
    assert hear.db.by_slug("st-anne")["billing"] == "credits"


@pytest.mark.parametrize("link", [False, True], ids=["card", "link"])
@pytest.mark.parametrize("size", VIEWPORTS)
def test_saved_method_is_named_on_start_and_account(size, link, page, hear, client, server, fake):  # noqa: F811
    pg, base = page, f"http://localhost:{server}"
    fill_start(pg, base, EMAIL)
    finish_start(pg, hear)
    pg.wait_for_url("**/start/done")
    fake.link = link
    save_card(client, hear, fake, hear.db.by_slug("st-anne"))
    pg.goto(base + "/start/done")
    pw.expect(pg.locator("#card-note")).to_have_text("Link saved." if link else "Card saved: visa ••4242.")
    pg.goto(base + "/account#billing")
    pw.expect(pg.locator("#card-row .grow")).to_have_text("Link" if link else "Visa ••4242 expires 12/30")
    text = pg.inner_text("body")
    assert not re.search(r"null|undefined|••(?!4242)", text), text


REFUSED = "Your saved payment method can't be charged any more: buy through the Stripe page instead."


@pytest.mark.parametrize("saved", [None, "card", "link"])
@pytest.mark.parametrize("size", VIEWPORTS)
def test_billing_texts_name_the_saved_method(size, saved, page, hear, client, server, fake):  # noqa: F811
    pg, expect, base = page, pw.expect, f"http://localhost:{server}"
    fill_start(pg, base, EMAIL)
    finish_start(pg, hear)
    pg.wait_for_url("**/start/done")
    fake.link = saved == "link"
    if saved:
        save_card(client, hear, fake, hear.db.by_slug("st-anne"))
    pg.goto(base + "/account?card=saved#billing")
    link, billing = saved == "link", pg.locator("#billing")
    expect(pg.locator("#buy-msg")).to_have_text(f"Your {'saved payment method' if link else 'card'} shows here within a minute.")
    expect(pg.locator("#buy-hint")).to_have_text({
        None: "Stripe's secure payment page opens. Hours don't expire.",
        "card": "One click charges your saved card (Visa ••4242). Hours don't expire.",
        "link": "One click charges your saved Link. Hours don't expire."}[saved])
    expect(pg.locator("#auto-hint")).to_have_text(
        f"After a meeting, when fewer than 1 paid language-hour is left, your {'Link' if link else 'card'} is charged "
        "for this bundle (at most once a day). Off by default." if saved else "Save a card first.")
    expect(billing.locator("h3").nth(1)).to_have_text("Link" if link else "Card")
    expect(pg.locator("#card-row + .hint")).to_have_text(
        "You sign in to Link on Stripe's secure page; Hear Church only saves that you use Link." if link else
        "You enter the card on Stripe's secure page; Hear Church only sees its brand and last 4 digits.")
    if not saved:
        return
    if link:
        assert "card" not in billing.inner_text().lower()

    # ---- the method was detached at Stripe: 1-click is refused, says why and opens Stripe's page
    fake.error = stripe.InvalidRequestError(DETACHED, None)
    held = []
    pg.route("**/api/hc/checkout", lambda r: held.append(r))   # so the message can be read before the page changes
    pg.click("#bundles button >> nth=0")
    expect(pg.locator("#confirm-text")).to_have_text(
        f"Buy 4 language-hours for $20 on {'Link' if link else 'Visa ••4242'}?")
    pg.click("#confirm-yes")
    expect(pg.locator("#buy-msg")).to_have_text(REFUSED)
    for _ in range(100):
        if held:
            break
        pg.wait_for_timeout(50)
    held.pop().continue_()
    pg.wait_for_url("https://checkout.stripe.com/**")
    assert fake.of("session")[-1][1]["mode"] == "payment"
    pg.unroute("**/api/hc/checkout")

    # ---- and when that page can't open either, the page says so
    pg.goto(base + "/account#billing")
    pg.route("**/api/hc/checkout", lambda r: r.fulfill(status=502, json={"detail": "Stripe didn't answer."}))
    pg.click("#bundles button >> nth=0")
    pg.click("#confirm-yes")
    expect(pg.locator("#buy-msg")).to_have_text("Stripe didn't answer.")

    # ---- a decline: Stripe's words for a card, no "card" for Link
    fake.error = stripe.CardError("Your card has insufficient funds.", None, "card_declined",
                                  json_body={"error": {"message": "Your card has insufficient funds."}})
    pg.click("#bundles button >> nth=0")
    pg.click("#confirm-yes")
    expect(pg.locator("#buy-msg")).to_have_text(
        "The payment was declined: insufficient funds." if link else "Your card has insufficient funds.")
    if link:
        assert "card" not in billing.inner_text().lower()

    # ---- remove: the question, its button, and the tab back to "nothing saved"
    pg.click("#card-remove")
    expect(pg.locator("#confirm-text")).to_have_text(
        f"Remove the saved {'Link' if link else 'card'}? Buying opens Stripe's page again, and automatic top-up turns off.")
    expect(pg.locator("#confirm-yes")).to_have_text("Remove Link" if link else "Remove card")
    pg.click("#confirm-yes")
    expect(pg.locator("#card-row")).to_contain_text("No card saved.")
    expect(billing.locator("h3").nth(1)).to_have_text("Card")
    expect(pg.locator("#auto-hint")).to_have_text("Save a card first.")


@pytest.mark.parametrize("size", VIEWPORTS)
def test_account_code_error_clears_and_success_stays(size, page, hear, client, server):  # noqa: F811
    pg = page
    good = new_code(client, type="free_hours", value=3)["code"]
    base = f"http://localhost:{server}"
    fill_start(pg, base, EMAIL)
    finish_start(pg, hear)
    pg.wait_for_url("**/start/done")
    pg.goto(base + "/account")
    pg.locator("#app-view").wait_for(state="visible")
    msg = pg.locator("#code-msg")
    for new in ("NOPE-NOPA", ""):
        pg.fill("#promo", "NOPE-NOPE")
        pg.click("#code-form button")
        pw.expect(msg).to_have_text("That code isn't valid.")
        pg.fill("#promo", new)
        assert not msg.is_visible()
    pg.fill("#promo", good)
    with pg.expect_response("**/api/hc/billing"):   # the page loads itself again after redeeming
        pg.click("#code-form button")
    pw.expect(pg.locator("#promo")).to_have_value("")
    pg.wait_for_timeout(300)
    assert msg.is_visible() and "good" in msg.get_attribute("class")
