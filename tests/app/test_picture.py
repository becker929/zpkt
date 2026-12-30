import base64

import pytest

from tests.app.test_several_models_in_rust import *  # noqa: F403


@pytest.mark.browser
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_picture(page, browser, scheme):
    say = page.models.say
    say["deepseek"] = lambda _: level("Hats", -3, "Softer hats")  # noqa: F405
    say["claude"] = lambda _: level("Hats", -5, "Hats behind the clap") + "\n" + "The clap and the hats land together, so I moved the hats back and left the clap."  # noqa: F405
    say["lfm3"] = lambda _: small("Hats", -2)  # noqa: F405
    pg = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme=scheme).new_page()
    pg.goto(page.app.url + "/daw/chat")
    pg.locator(".play:enabled").wait_for()

    def shot(name):
        pg.wait_for_timeout(400)
        data = base64.b64encode(pg.screenshot()).decode()
        print(f"\nPIC {scheme}-{name} BEGIN")
        for at in range(0, len(data), 4000):
            print("PIC64 " + data[at : at + 4000])
        print("PIC END")

    shot("start")
    page.models.holds("lfm3")
    pg.get_by_label("What should change?").fill("hats a bit further back")
    pg.get_by_role("button", name="Send to DeepSeek").click()
    pg.locator("body:not(.works)").wait_for()
    pg.wait_for_timeout(300)
    pg.locator("#to [data-to=claude]").click()
    pg.locator("body:not(.works)").wait_for()
    pg.locator("#to [data-to=lfm3]").click()
    pg.locator(".take .key[data-key=A]:enabled").wait_for()
    shot("thinks")
    page.models.lets("lfm3")
    pg.locator("body:not(.works)").wait_for()
    pg.locator(".take .key[data-key=A]").click()
    shot("three")
