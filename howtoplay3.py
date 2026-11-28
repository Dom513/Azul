"""howtoplay3.py - how-to-play tutorial screen (replaces howtoplay.py).

Public API:
  HowToPlay()  - Page; recreated on every visit (registered "always"), starts on page 0.
    idx                      - current page (0 .. len(PAGES)-1)
    build(change_angles=True) - False keeps the current button angles (used when paging).
    next_image() / prev_image() - change page; the next/prev buttons are hidden at the ends.

Each page shows its text lines plus tutorial_<idx+1>.png. Buttons are, in order: back to "menu",
next, previous.

Uses from globals3: Page, UIButton, UIImage, UIText, back_button, game_state, switch_scene
"""

from globals3 import Page, UIButton, UIImage, UIText, back_button, game_state, switch_scene

PAGES = [
    ["The aim of Azul is to put tiles in your",
     "5x5 grid. You do this by filling the rows",
     "on the left of your gameboard.",
     "",
     "Each turn, you take all tiles of one",
     "colour from one of the factories (circles).",
     "For example, I may take the three yellow",
     "tiles from the leftmost factory."],
    ["You then place these tiles in one of",
     "your rows. If you fill a row, then at",
     "the end of the round, that colour tile",
     "will be placed in your 5x5 grid.",
     "",
     "The remaining tiles from the factory",
     "(in this case just the red tile) are",
     "pushed to the centre. The centre then",
     "becomes a factory of its own."],
    ["If you are the first to take tiles from",
     "the centre, you must also take the tile",
     "marked with a \"1\". This tile means you",
     "will go first next round, but it goes in",
     "your minus points section.",
     "",
     "Any tiles in this section at the end of",
     "the round will give you the negative",
     "points shown."],
    ["Also, if you take too many tiles for a",
     "row, any overflow tiles must go in your",
     "minus points section too.",
     "",
     "In this example, I took two green tiles",
     "but there was only space for one in the",
     "row, so the other goes to the minus points",
     "section. The maximum number of minus",
     "points you can get in one round is -14."],
    ["You can only place tiles in a row which",
     "is either empty or has that colour tile",
     "in it, and which doesn't already have",
     "that colour tile in the corresponding",
     "row in your 5x5 grid.",
     "",
     "If you have no available rows, you must",
     "put all the tiles you are taking into",
     "your minus points section."],
    ["Once all the tiles have been taken from",
     "the factories and the centre, the round",
     "ends. One by one, starting with the top",
     "row, any full rows have their colour tile",
     "placed in the grid. Any unfinished rows",
     "stay as they are for the next round."],
    ["When added to the 5x5 grid, a tile scores",
     "points for how many tiles it touches",
     "vertically and horizontally, including",
     "itself (or 1 point for just the tile if it",
     "isn't touching any). In the first example,",
     "Green scores, 1, Blue scores 1 then Purple",
     "scores 2 as it is touching the blue.",
     "In the second example, Purple scores 6",
     "(4 Horizontal + 2 Vertical)"],
    ["When one player gets a full horizontal",
     "row in their 5x5 grid, the game will end",
     "at the end of that round. Players then",
     "get bonus points for having:",
     "full horizontal rows (2 points each)",
     "full vertical columns (7 points each)",
     "all 5 of one colour tile (10 points each)."],
]

TEXT_SIZE = {True: 0.065, False: 0.05}
HELLO_POS = {True: (0.5, 0.15), False: (0.6, 0.12)}
IMAGE_POS = {True: (0.8, 0.525), False: (0.5, 0.685)}
IMAGE_SIZE = {True: 0.73, False: 1.05}
BUTTON_SIZE = 0.2
BACK_SIZE = BUTTON_SIZE * 0.75
NEXT_POS = {True: (0.93, 0.65), False: (0.87, 0.65)}
PREV_POS = {True: (0.67, 0.65), False: (0.13, 0.65)}
NAV_SIZE = {True: BUTTON_SIZE * 0.5, False: BUTTON_SIZE * 0.75}


def line_position(i, landscape):
    return (0.33, 0.35 + i * 0.062) if landscape else (0.5, 0.19 + i * 0.0275)


class HowToPlay(Page):
    def __init__(self):
        self.idx = 0
        super().__init__()

    def build(self, change_angles=True):
        (sw, sh) = game_state.screen_dimensions
        landscape = game_state.landscape
        self.create_text(landscape)
        self.create_buttons(sw, sh, game_state.landscape, change_angles)
        self.create_image(landscape)
        super().build()

    def create_text(self, landscape):
        self.texts.clear()
        size = TEXT_SIZE[landscape]
        self.texts.append(UIText("How To Play", HELLO_POS[landscape], size * 2.2))
        for i, line in enumerate(PAGES[self.idx]):
            self.texts.append(UIText(line, line_position(i, landscape), size))

    def create_buttons(self, sw, sh, wide, change_angles):
        angle_for = self.angle_picker(change_angles)
        self.buttons.clear()

        back = back_button(sw, sh, lambda: switch_scene("menu"), BACK_SIZE, angle_for(0))
        next_button = UIButton(NEXT_POS[wide], NAV_SIZE[wide], "next.png", "next_clicked.png", angle_for(1),
                               self.next_image, visible=self.idx < len(PAGES) - 1)
        prev_button = UIButton(PREV_POS[wide], NAV_SIZE[wide], "previous.png", "previous_clicked.png", angle_for(2),
                               self.prev_image, visible=self.idx > 0)
        self.buttons.extend([back, next_button, prev_button])

    def create_image(self, landscape):
        self.titles.clear()
        self.titles.append(UIImage(f"tutorial_{self.idx + 1}.png", IMAGE_POS[landscape], IMAGE_SIZE[landscape]))

    def next_image(self):
        self.idx += 1
        self.build(change_angles=False)

    def prev_image(self):
        self.idx -= 1
        self.build(change_angles=False)