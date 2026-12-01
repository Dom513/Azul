"""menu3.py - main menu screen (replaces menu2.py).

Public API:
  Menu()  - Page; recreated on every visit (registered "always"), so button angles re-randomise.
    build()  - title image, five navigation buttons and decorative tile buttons.

Navigation buttons (callback -> scene): settings -> "settings",
  single player -> "single_player_continue_game", local multiplayer -> "multiplayer_mode",
  support -> "support", how to play -> "how_to_play".
Decorative tile buttons have no clicked image (disabled, no glow, no callback).

Welcome popup: shown only on a brand new install (no gamestate.json yet; game_state.welcome_seen), once, and
instead of the news popup. Edit WELCOME_* below.

News popup: shown once, the first time the menu opens after an install/update (game_state.news_seen_id, saved in
gamestate.json, which an update wipes). To change it for a release, edit NEWS_TITLE / NEWS_LINES / NEWS_BUTTONS below.
Each button is (art name, label, fallback plate, scene to open or None to just close); art_button uses
<art name>.png + <art name>_clicked.png if they exist, else a labelled tile.

Uses from globals3: Page, Popup, TextPlateButton, UIButton, UIImage, art_button, game_state, hide, show, switch_scene
"""

import random

import pygame

from globals3 import Page, Popup, TextPlateButton, UIButton, UIImage, art_button, game_state, hide, show, switch_scene

# ---- news popup content: edit for each update ----
NEWS_TITLE = "What's New!"
NEWS_LINES = ["Online multiplayer has been", "improved! Now you can share", "your room codes with friends", "with the click of a button."]
NEWS_BUTTONS = [("online_play", "Play online", "blue_tile.png", "online_menu"),
                ("close", "Close", "red_tile.png", None)]
NEWS_ID = "Share room codes"  # change this whenever NEWS_* changes, so the popup shows again

# ---- welcome popup: only ever shown on a brand new install, and then instead of the news popup ----
WELCOME_TITLE = "Welcome to AzuGo!"
WELCOME_LINES = ["Thanks for downloading!", "New to Azul? Check out the", "How To Play guide before your", "first game."]
WELCOME_BUTTONS = [("how_to_play", "How to play", "green_tile.png", "how_to_play"),
                   ("close", "Close", "red_tile.png", None)]

TILE_IMAGES = ["red_tile.png", "blue_tile.png", "green_tile.png", "yellow_tile.png", "purple_tile.png"]

# (label, tile, target scene) in the same order as the position tables below
NAV_BUTTONS = [
    ("Settings", "yellow_tile.png", "settings"),
    ("Single Player", "red_tile.png", "single_player_continue_game"),
    ("Multi Player", "blue_tile.png", "multiplayer_mode"),
    ("Support", "purple_tile.png", "support"),
    ("How To Play", "green_tile.png", "how_to_play"),
]

# layout data, keyed by landscape (True) / portrait (False)
TITLE_POS = {True: (0.5, 0.18), False: (0.5, 0.2)}
TITLE_SIZE = 0.225
NAV_SIZE = {True: 0.24, False: 0.26}
NAV_POSITIONS = {
    True: [(0.5, 0.47), (0.35, 0.7), (0.65, 0.7), (0.78, 0.42), (0.22, 0.42)],
    False: [(0.49, 0.535), (0.32, 0.7), (0.68, 0.7), (0.72, 0.37), (0.33, 0.37)],
}
TEXT_SIZES = [(0.26, 1), (0.26, 1), (0.26, 1), (0.26, 1), (0.65, 0.65)]
DECORATION_POSITIONS = {
    True: [(0.01, 0.2), (0.98, 0.02), (0.1, 0.8), (0.5, 0.96), (0.85, 0.83), (0.98, 0.48)],
    False: [(0.05, 0.03), (-0.01, 0.5), (0.15, 0.88), (0.52, 0.99), (0.92, 0.86), (0.8, 0.02), (1, 0.54)],
}


class NewsPopup(Popup):
    """Title, text lines and buttons (the NEWS_* or WELCOME_* constants). It is the Menu's modal (Page gates its events)."""

    def __init__(self, parent, title, lines, buttons):
        self.title, self.lines, self.button_specs = title, lines, buttons
        super().__init__(parent, 1)

    def build(self):
        sw, sh = game_state.screen_dimensions
        land = game_state.landscape
        width, height = (sw * 0.5, sh * 0.6) if land else (sw * 0.85, sh * 0.4)
        self.original_rect = pygame.Rect(int(sw / 2 - width / 2), int(sh / 2 - height / 2), int(width), int(height))
        super().build()
        rect, unit = self.original_rect, game_state.unit
        self.texts = []
        self.add_text(self.title, 0.1, rect.y + rect.height * 0.15)
        for i, line in enumerate(self.lines):
            self.add_text(line, 0.055, rect.y + rect.height * 0.32 + i * unit * 0.07)
        self.buttons = []
        n = len(self.button_specs)
        for i, (name, label, plate, scene) in enumerate(self.button_specs):
            pos = ((rect.x + rect.width * (i + 1) / (n + 1)) / sw, (rect.y + rect.height * 0.8) / sh)
            self.buttons.append(art_button(name, label, plate, pos, 0.15 if land else 0.175,
                                           lambda scene=scene: self.parent.close_news(scene)))


class Menu(Page):
    def build(self):
        (sw, sh) = game_state.screen_dimensions
        landscape = game_state.landscape
        self.create_title(landscape)
        self.create_buttons(landscape)
        # the popup is only made when there is something to show; Page.build() builds it with the rest.
        # First install: the welcome popup, and the news is marked seen so it doesn't follow it.
        first_install = not game_state.welcome_seen
        news = self.modal is None and (first_install or game_state.news_seen_id != NEWS_ID)
        if news:
            content = (WELCOME_TITLE, WELCOME_LINES, WELCOME_BUTTONS) if first_install \
                else (NEWS_TITLE, NEWS_LINES, NEWS_BUTTONS)
            self.modal = NewsPopup(self, *content)
        super().build()
        if news:
            game_state.welcome_seen = True
            game_state.news_seen_id = NEWS_ID
            game_state.save()
            show(self.modal)

    def close_news(self, scene=None):
        if self.modal is not None:
            hide(self.modal)
        if scene:
            switch_scene(scene)

    def on_back(self):
        if self.modal is not None and self.modal.visible:
            self.close_news()
        else:
            game_state.running = False

    def create_title(self, landscape):
        self.titles.clear()
        self.titles.append(UIImage("title.png", TITLE_POS[landscape], TITLE_SIZE))

    def create_buttons(self, landscape):
        self.buttons.clear()
        size_ratio = NAV_SIZE[landscape]

        for (label, plate, scene), pos_ratio, (text_size, line_spacing) in zip(NAV_BUTTONS, NAV_POSITIONS[landscape], TEXT_SIZES):
            self.buttons.append(TextPlateButton(label, pos_ratio, size_ratio, random.randint(-20, 20),
                                                lambda scene=scene: switch_scene(scene), plate=plate,
                                                text_size=text_size, line_spacing=line_spacing))

        for pos_ratio in DECORATION_POSITIONS[landscape]:
            self.buttons.append(UIButton(pos_ratio, size_ratio, random.choice(TILE_IMAGES),
                                         angle=random.randint(-20, 20)))