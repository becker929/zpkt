import base64
from typing import Any
import pytest
from tests.app.test_chat_page import app, PAGE, IPHONE, LIAR  # noqa
@pytest.mark.parametrize("scheme,w,h", [("dark", 393, 560), ("light", 360, 640)])
def test_pics(app: Any, browser: Any, scheme: str, w: int, h: int) -> None:
    pg = browser.new_context(viewport={"width": w, "height": h}, color_scheme=scheme, has_touch=True, is_mobile=True, user_agent=IPHONE).new_page()
    pg.add_init_script(LIAR); pg.goto(app.url + PAGE); pg.locator(".play:enabled").wait_for()
    b = pg.get_by_label("What should change?"); b.fill("hats 6 dB down in bars 17 to 20"); b.press("Enter"); pg.locator(".key[data-key=before]:enabled").wait_for(); pg.wait_for_function("Player.playing")
    pg.evaluate("leaves(true); made[0].lie = {state: 'interrupted', dead: true}; leaves(false)"); pg.locator("#again:visible").wait_for(); pg.wait_for_timeout(300)
    print(f"\nPIC {scheme}-{w}-again " + base64.b64encode(pg.screenshot(type="jpeg", quality=60)).decode(), flush=True)
