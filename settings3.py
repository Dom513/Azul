"""settings3.py - settings screen (replaces settings2.py).

Public API:
  Settings()  - Page; created once and kept (registered "once"). switch_scene sets .prev_page to the
                scene we came from; the back button returns there (falls back to "menu").
    build(change_angles=True)  - False keeps the current button angles (used by the toggles).
    on_back()                   - Android back key / ESC: returns to prev_page (falls back to "menu").
    set_option(setting, value)   - setting "mode" ("light"|"dark": changes the background), "colour_blind"
                                   ("on"|"off": reloads the board art of every existing game scene) or
                                   "difficulty" ("easy"|"medium"|"hard"|"evil"); sets it on game_state, saves.

The title is text. Light/dark are image buttons; colour blind and difficulty are TextPlateButtons (PLATES).
The button matching the current game_state value always shows its glow.

Uses from globals3: Page, TextPlateButton, UIButton, UIText, back_button, game_state, switch_scene
"""

from globals3 import Page, TextPlateButton, UIButton, UIText, back_button, game_state, switch_scene

# (setting, value, image, clicked image, landscape position, portrait position); image None = see PLATES
OPTION_BUTTONS = [
    ("mode", "light", "light_mode.png", "light_mode_clicked.png", (0.14, 0.65), (0.37, 0.42), None),
    ("mode", "dark", "dark_mode.png", "dark_mode_clicked.png", (0.26, 0.65), (0.63, 0.42), None),
    ("colour_blind", "on", None, None, (0.44, 0.65), (0.37, 0.63), 0.45),
    ("colour_blind", "off", None, None, (0.56, 0.65), (0.63, 0.63), 0.45),
    ("difficulty", "easy", None, None, (0.74, 0.55), (0.2, 0.84), 0.35),
    ("difficulty", "medium", None, None, (0.86, 0.55), (0.4, 0.84), 0.26),
    ("difficulty", "hard", None, None, (0.74, 0.75), (0.6, 0.84), 0.35),
    ("difficulty", "evil", None, None, (0.86, 0.75), (0.8, 0.84), 0.35),
]
# value -> (label, tile) for the TextPlateButtons
PLATES = {
    "on": ("On", "blue_tile.png"),
    "off": ("Off", "red_tile.png"),
    "easy": ("Easy", "green_tile.png"),
    "medium": ("Medium", "yellow_tile.png"),
    "hard": ("Hard", "red_tile.png"),
    "evil": ("Evil", "purple_tile.png"),
}
BUTTON_SIZE = 0.17
BACK_SIZE = BUTTON_SIZE * 0.75

# (message, landscape position, portrait position)
LABELS = [
    ("Light/Dark Mode", (0.2, 0.5), (0.5, 0.34)),
    ("Colour Blind Mode", (0.5, 0.5), (0.5, 0.55)),
    ("CPU Difficulty", (0.8, 0.4), (0.5, 0.76)),
]
TITLE_POS = {True: (0.5, 0.18), False: (0.5, 0.18)}
TITLE_SIZE = {True: 0.15, False: 0.13}
LABEL_SIZE = {True: 0.07, False: 0.09}


class Settings(Page):
    def build(self, change_angles=True):
        (sw, sh) = game_state.screen_dimensions
        landscape = game_state.landscape
        self.create_text(landscape)
        self.create_buttons(sw, sh, landscape, change_angles)
        super().build()

    def on_back(self):
        # Android back key / ESC: return to the scene that opened Settings (or the
        # menu). Stops the back key from orphaning a running online game by sending
        # the player to the menu instead of back where they came from.
        switch_scene(self.prev_page or "menu")

    def create_text(self, landscape):
        self.texts.clear()
        self.texts.append(UIText("Settings", TITLE_POS[landscape], TITLE_SIZE[landscape]))
        for message, land_pos, port_pos in LABELS:
            self.texts.append(UIText(message, land_pos if landscape else port_pos, LABEL_SIZE[landscape]))

    def create_buttons(self, sw, sh, landscape, change_angles):
        angle_for = self.angle_picker(change_angles)
        self.buttons.clear()

        for i, (setting, value, image, clicked, land_pos, port_pos, text_size) in enumerate(OPTION_BUTTONS):
            callback = lambda s=setting, v=value: self.set_option(s, v)
            pos = land_pos if landscape else port_pos
            if image:
                button = UIButton(pos, BUTTON_SIZE, image, clicked, angle_for(i), callback)
            else:
                label, plate = PLATES[value]
                button = TextPlateButton(label, pos, BUTTON_SIZE, angle_for(i), callback, plate=plate, text_size=text_size)
            button.always_show_glow = getattr(game_state, setting) == value
            self.buttons.append(button)

        self.buttons.append(back_button(sw, sh, self.on_back, BACK_SIZE,
                                        angle_for(len(OPTION_BUTTONS))))

    def set_option(self, setting, value):
        setattr(game_state, setting, value)
        if setting == "mode":
            game_state.get_background()
        elif setting == "colour_blind":
            for scene in game_state.scenes.values():
                for game_board in getattr(scene, "game_boards", []):
                    game_board.reload_image()
        self.build(change_angles=False)
        game_state.save()