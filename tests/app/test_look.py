"""Pictures for a look. Never merged."""
import base64, json, random
from pathlib import Path
import pytest
from scripts import sessions
from tests.app.test_chat_page import PAGE, app  # noqa
from zpkt.daw import runs, edits

@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_pics(app, browser, tmp_path, scheme):
    held = json.loads(Path("scripts/data/hw003-dec29.json").read_text())["song"]
    held["lines"] = [x for x in held["lines"] if not x.startswith(("Hats bus", "perc", "Bass", "Fills", "Saw chord", "Transitions", "fx kit"))]
    rnd = random.Random(3); held["name"] = "HW003 in tones"
    for n, (name, row) in enumerate(held["tracks"].items()):
        if row.get("kind") == "group": continue
        row.setdefault("hz", 200 + 9 * n); row.setdefault("db", -14)
        if not row.get("bars"):
            a = rnd.randrange(1, 60, 4); row["bars"] = [[a, a + rnd.choice([3, 7, 15])]]
    project = sessions.made_up(tmp_path / "big", held)
    for n, t in enumerate(project.data["tracks"]):
        t["xml"] = project.put(f'<T><Color Value="{(n * 7) % 56}" /></T>'.encode())
        t["devices"] = []
    project.save()
    pg = browser.new_context(viewport={"width": 390, "height": 763}, device_scale_factor=2, color_scheme=scheme, has_touch=True).new_page()
    def shot(name):
        print(f"\nPIC {scheme}-{name} {base64.b64encode(pg.screenshot(type='jpeg', quality=70)).decode()}", flush=True)
    pg.goto(app.url + PAGE)
    pg.locator("#song").select_option("HW003 in tones")
    pg.locator(".play:enabled").wait_for(timeout=60000)
    shot("chat")
    pg.get_by_role("tab", name="Song").click()
    pg.locator("#tlrows .cc path").first.wait_for(); pg.wait_for_timeout(2500)
    pg.get_by_role("button", name="Play", exact=True).click(); pg.wait_for_timeout(1500)
    shot("song")
    pg.get_by_role("button", name="Zoom in").click(); pg.get_by_role("button", name="Zoom in").click(); pg.get_by_role("button", name="Taller tracks").click(); pg.wait_for_timeout(600)
    shot("zoomed")
    pg.locator("#tlrows .trk .rg.muted:visible").first.click(position={"x": 4, "y": 4}); pg.wait_for_timeout(400)
    shot("clip")
