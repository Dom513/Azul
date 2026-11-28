"""support3.py - donation screen (replaces support.py).

Public API:
  Support()  - Page; recreated on every visit (registered "always").
    build()  - heading, thank-you text, a monzo button, a Play Store review button and a back
               button to "menu" with a random angle.
  play_store_url() - Play Store page of the installed app; the package name is read at run time, so the
                     azugo and azugouk builds each link to themselves.

Uses from globals3: IS_ANDROID, Page, TextPlateButton, UIText, back_button, game_state, log_once, switch_scene
"""

import random
import webbrowser

from globals3 import IS_ANDROID, Page, TextPlateButton, UIText, back_button, game_state, log_once, switch_scene

MONZO_URL = "https://monzo.me/dominicwilde2?h=nMr8cf"  # TODO: real link
FALLBACK_PACKAGE = "com.dwgame.azugouk"  # desktop has no package name to read

TEXT_SIZE = {True: 0.07, False: 0.065}
HELLO_POS = {True: (0.5, 0.15), False: (0.5, 0.16)}

# (message, position) per line
INFO_LINES = {
    True: [("Thank you so much for playing my game.", (0.5, 0.3)),
           ("I want to keep it free and", (0.25, 0.44)),
           ("without ads, so any donations", (0.25, 0.5)),
           ("would be greatly appreciated!", (0.25, 0.56)),
           ("If not, please consider leaving", (0.75, 0.44)),
           ("a review on the Play Store.", (0.75, 0.5))],
    False: [("Thank you so much for", (0.5, 0.24)),
            ("playing my game!", (0.5, 0.2725)),
            ("I want to keep it free and", (0.5, 0.3275)),
            ("without ads, so any donations", (0.5, 0.36)),
            ("would be greatly appreciated!", (0.5, 0.3925)),
            ("If not, please consider leaving", (0.5, 0.445)),
            ("a review on the Play Store.", (0.5, 0.4775))],
}
# (label, positions by landscape, plate, link function)
LINK_BUTTONS = [
    ("Donate", {True: (0.3, 0.78), False: (0.3, 0.67)}, "blue_tile.png", lambda: MONZO_URL),
    ("Leave a Review", {True: (0.7, 0.78), False: (0.7, 0.67)}, "green_tile.png", lambda: play_store_url()),
]
LINK_SIZE = {True: 0.24, False: 0.25}
BACK_SIZE = 0.2 * 0.75


def play_store_url():
    package = FALLBACK_PACKAGE
    if IS_ANDROID:
        try:
            from jnius import autoclass
            package = autoclass("org.kivy.android.PythonActivity").mActivity.getPackageName()
        except Exception:  # noqa: BLE001 - link to the fallback rather than crash
            log_once("could not read the package name")
    return f"https://play.google.com/store/apps/details?id={package}"


def open_url(url):
    if not IS_ANDROID:
        webbrowser.open(url)
        return
    try:
        from jnius import autoclass
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        autoclass("org.kivy.android.PythonActivity").mActivity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    except Exception:  # noqa: BLE001
        log_once("could not open a link")


class Support(Page):
    def build(self):
        (sw, sh) = game_state.screen_dimensions
        landscape = game_state.landscape
        self.create_text(landscape)
        self.create_buttons(sw, sh, landscape)
        super().build()

    def create_text(self, landscape):
        self.texts.clear()
        size = TEXT_SIZE[landscape]
        self.texts.append(UIText("Hello!", HELLO_POS[landscape], size * 2))
        for message, pos in INFO_LINES[landscape]:
            self.texts.append(UIText(message, pos, size))

    def create_buttons(self, sw, sh, landscape):
        self.buttons.clear()
        self.buttons.append(back_button(sw, sh, lambda: switch_scene("menu"), BACK_SIZE, random.randint(-20, 20)))
        for label, pos, plate, url in LINK_BUTTONS:
            self.buttons.append(TextPlateButton(label, pos[landscape], LINK_SIZE[landscape],
                                                random.randint(-12, 12), lambda url=url: open_url(url()),
                                                plate=plate, text_size=0.3, line_spacing=0.8))