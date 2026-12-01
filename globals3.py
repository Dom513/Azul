"""globals3.py - shared engine for AzuGo (replaces globals2.py). Import names explicitly.
Call pygame.init() BEFORE importing this module (GameState opens the display on import).

A. CORE
  FPS, base_path, resources_path, IS_DESKTOP_WINDOWS, noop()
  TILE_COLOURS, WALL_ROWS[r] (rotated wall row), WALL_COL[r][colour], MINUS_SCORES
  resources.load_image(name, size=None, angle=None) / .font(size) / .clear()
  game_state: running, scenes, current_scene, rects_to_draw, mode, difficulty, colour_blind, news_seen_id, welcome_seen,
    single_player_number_of_players / multiplayer_number_of_players (default 2), player_names, online_name,
    landscape (property, use instead of sw >= sh: always False on Android, which is portrait-locked),
    text_col, border_col, player_cols, bg_image, popup_image, tile_size_ratio,
    fullscreen, screen_dimensions, unit, pointer_pos, pointer_visible
    .get_background() .mark_dirty(rect=None) .save() .set_screen(w=None, h=None)
    .update_pointer()
  get_event_pos(page, event); equal_top_left_ratio(side, ratio, menu_button=False)
  corner_ratio(sw, sh, land=0.15, port=0.15); crop_image_to_octagon(image, rect, cut_size,
    border_colour=None, border_thickness=0, colour=None)
  wall_tile_score(cells, row, col, exact=True)  (cells: 5x5, empty is None or "-")
  log_once(message)

B. UI (plain classes, not pygame Sprites)
  UIButton(pos_ratio, height_ratio, image, clicked_image=None, angle=None, callback=noop,
    visible=True): angle, visible, always_show_glow, rect, build(), handle_event(e), draw(s)
  UIImage(path, pos_ratio, height_ratio); UIText(message, pos_ratio, size_ratio, color=None)
    + set_message(m); UITextInput(rect, colour, initial_text, max_len=None, allowed=None,
    upper=False, initial_is_value=True, player=None) + .value
  show(s), hide(s), snap(s, pos, size=None), move(s, pos, size, speed=None)
  TextPlateButton(label, pos_ratio, height_ratio, angle=None, callback=noop, visible=True, plate="blue_tile.png",
    text_size=0.26, line_spacing=1.0)
  art_button(name, label, plate, pos_ratio, size_ratio, callback, angle=None)  <name>.png + <name>_clicked.png
    if both exist, else a labelled tile;  fit_ratio(message, ratio, max_width)

C. PAGES AND SCENES
  Page(prev_page=None): lists buttons, text_inputs, titles, texts, sprites, popups;
    active_finger, needs_build, screen (lazy); build(), handle_event(e), update(dt),
    draw(surface, clip=None, clear=False); hooks handle_world_event(e), draw_overlay(surface)
    modal (a Popup drawn last; while visible it gets every event); angle_picker(change_angles, spread=10)
  register_scene(name, factory, mode="always"|"once"); switch_scene(name)
    built-in scenes: single_player_num_players, multiplayer_num_players, input_players,
    single_player_continue_game, multiplayer_continue_game
  handle_resize(w, h); back_button(sw, sh, callback, size_ratio=0.15, angle=None)
  NumOfPlayers(next_page), ContinueGame(next_page), PlayerNames()

D. BOARD, POPUPS, GAME PAGE
  TileGroup (ordered, idempotent add, silent remove); Tile(parent, idx, colour)
  Factory(parent, idx), Pot(Factory), Tower(parent, idx).can_place(tile), tile_coords, rect
  GameBoard(parent, idx): grid[5][5] (Tile|None), tiles, towers[0..5] (0 = minus), texts[0..2],
    tile_coords, colour_grid(), place_tile(tile, tile_index), score_tile(location,
    minus_tower=False, show_tile_score=True) (location=(row,col) or minus slot), reload_image(),
    extended_rect, move_made, player_pos, score, text_messages
  transfer_tiles(tiles, source, target, minus_tower, source_is_pot=False) -> poses
  Popup (+ add_text(message, ratio, y)), NewRoundPopup(parent, idx), EndGamePopup(parent, idx), end_game_menu()
  GamePage(type, player_names=None): number_of_players, game_boards, factories, pot,
    round_number, scoring, scoring_end_game, animating, skip_button, new_round_popup,
    end_game_popup, next_round_starting_game_board, tile_size, game_board_coords/sizes
    populate, start_new_round, start_scoring, finish_scoring, board_at(pos),
    execute_move(source, colour, tower, board), start_rotating_game_boards()
    hooks: start_next_turn, on_move_made, scoring_board, advance_scoring_board,
      advance_end_game_board, begin_next_round, on_scoring_pass_begin, on_game_end_detected,
      can_interact; class attrs END_BLOCKS_DELAY=0.1, END_POPUP_DELAY=1.0; player_count()
    leave_to_menu / play_again (end popup buttons); is_idle(); position_for(board, first_idx)
  SeatedGame(type, player_names=None): GamePage with current_player_idx (1-based) and the turn/scoring hooks
    shared by SinglePlayer and OnlineGame (END_BLOCKS_DELAY=0, END_POPUP_DELAY=0.5); scored_first();
    _set_bar(fraction or None) drives the turn bar under the status text
"""

import json
import logging
import math
import os
import random
import re
import sys
from collections import Counter
from pathlib import Path

import pygame
from pygame.locals import FULLSCREEN, RESIZABLE, SCALED


# =====================================================================
# A. CORE
# =====================================================================

if getattr(sys, "frozen", False):  # packaged executable
    base_path = Path(sys._MEIPASS)
else:
    base_path = Path(__file__).parent
resources_path = base_path / "resources"

FPS = 30
PORTRAIT_MAX_WIDTH_RATIO = 0.5   # portrait: sizes stop growing once width > this * height
IS_DESKTOP_WINDOWS = sys.platform in ("win32", "cygwin")
IS_ANDROID = "ANDROID_ARGUMENT" in os.environ  # locked to portrait there (buildozer.spec: orientation = portrait)

TILE_COLOURS = ["red", "blue", "yellow", "green", "purple"]
_WALL_BASE = ["purple", "green", "red", "yellow", "blue"]
WALL_ROWS = [_WALL_BASE[r:] + _WALL_BASE[:r] for r in range(5)]
WALL_COL = [{colour: row.index(colour) for colour in row} for row in WALL_ROWS]
MINUS_SCORES = [-1, -1, -2, -2, -2, -3, -3]
FONT_PATH = resources_path / "boucherie.ttf"

_logged_messages = set()


def noop():
    return None


def log_once(message):
    """Log a warning the first time a distinct message is seen."""
    if message not in _logged_messages:
        _logged_messages.add(message)
        logging.getLogger("azugo").warning(message)


def data_path(name):
    """Where saved data lives. On Android the app folder is wiped on every update, so use the parent files
    dir (ANDROID_PRIVATE), which survives updates. Elsewhere, the working directory as before."""
    private = os.environ.get("ANDROID_PRIVATE")
    return os.path.join(private, name) if private else name


class ResourceManager:
    def __init__(self):
        self.cache = {}
        self.rotated = {}  # random button angles make endless keys, so this part is bounded
        self.fonts = {}
        self.sources = {}  # decoded PNGs by filename, so a new size/angle does not re-read the file
        pygame.font.init()

    def load_image(self, filename, size=None, angle=None):
        """Load an image, optionally scaled to size and rotated by angle (degrees)."""
        key = (filename, size, angle)
        cache = self.rotated if angle else self.cache
        img = cache.get(key)
        if img is not None:
            return img
        img = self.sources.get(filename)
        if img is None:
            raw = pygame.image.load(resources_path / filename)
            if "background" in filename:
                img = raw.convert()  # big and loaded once per size: not worth keeping the source
            else:
                img = self.sources[filename] = raw.convert_alpha()
        if angle:
            w, h = size
            rad = math.radians(abs(angle))
            rotated_size = (int(abs(w * math.cos(rad)) + abs(h * math.sin(rad))),
                            int(abs(h * math.cos(rad)) + abs(w * math.sin(rad))))
            if img.get_width() == img.get_height() and w == h:
                # square source: scale first (cheap), then a smooth rotation
                img = pygame.transform.rotozoom(pygame.transform.smoothscale(img, (w, h)), angle, 1)
            else:  # non-square sources keep the original order
                img = pygame.transform.smoothscale(pygame.transform.rotate(img, angle), rotated_size)
        elif size:
            img = pygame.transform.smoothscale(img, size)
        if angle:
            _cache_put(cache, key, img, 120)
        else:
            cache[key] = img
        return img

    def font(self, size):
        font = self.fonts.get(size)
        if font is None:
            font = self.fonts[size] = pygame.font.Font(FONT_PATH, size)
        return font

    def clear(self):
        self.cache.clear()
        self.rotated.clear()


resources = ResourceManager()


class GameState:
    """Global state: display, theme, difficulty, scenes, dirty rects, pointer."""

    def __init__(self):
        self.running = True
        self.scenes = {}
        self.current_scene = "menu"
        self.rects_to_draw = []
        self._bg_cache = {}
        self.tile_size_ratio = 0.065
        self.single_player_number_of_players = 2
        self.multiplayer_number_of_players = 2
        self.player_names = [f"Player {i + 1}" for i in range(4)]
        self.pointer_pos = (-1, -1)
        self.pointer_visible = True
        self.text_col = "#300000"
        self.online_name = "Player"
        self.set_screen()
        self.load_game_state()
        self.get_background()

    @property
    def landscape(self):
        """The one layout test: width >= height on desktop, never on Android."""
        sw, sh = self.screen_dimensions
        return not IS_ANDROID and sw >= sh

    @property
    def unit(self):
        sw, sh = self.screen_dimensions
        if self.landscape:
            return min(sh, sw // 2)
        return int(min(sw, sh * PORTRAIT_MAX_WIDTH_RATIO))

    def set_screen(self, w=None, h=None):
        """(Re)create the display. Windows is resizable; everything else is fullscreen."""
        if IS_DESKTOP_WINDOWS:
            w = w or 270
            h = h or 550
            flags = RESIZABLE
        else:
            info = pygame.display.Info()
            w, h = info.current_w, info.current_h
            flags = FULLSCREEN | SCALED
        self.fullscreen = pygame.display.set_mode((w, h), flags)
        self.screen_dimensions = (w, h)
        resources.clear()
        self._bg_cache.clear()

    def load_game_state(self):
        self.mode, self.difficulty, self.colour_blind = "light", "medium", "off"
        self.news_seen_id = "New"  # menu news popup has been shown
        self.welcome_seen = True   # existing players (a save file without the key) never get the welcome
        try:
            with open(data_path("gamestate.json"), "r") as f:
                data = json.load(f)
            loaded = (data["mode"], data["difficulty"], data["colour_blind"])
            self.news_seen_id = str(data.get("news_seen_id", "New"))
            self.online_name = str(data.get("online_name", "Player"))
            self.welcome_seen = bool(data.get("welcome_seen", True))
        except FileNotFoundError:
            self.welcome_seen = False  # no save file at all: a brand new install
            return
        except (OSError, json.JSONDecodeError, KeyError, TypeError, AttributeError):
            return
        self.mode, self.difficulty, self.colour_blind = loaded

    def save(self):
        try:
            with open(data_path("gamestate.json"), "w") as f:
                json.dump({"mode": self.mode, "difficulty": self.difficulty,
                           "colour_blind": self.colour_blind, "news_seen_id": self.news_seen_id,
                           "online_name": self.online_name, "welcome_seen": self.welcome_seen}, f)
        except OSError:
            log_once("could not save gamestate.json")

    def mark_dirty(self, rect=None):
        """No rect: redraw everything. With a rect: add it to this frame's dirty rects."""
        if rect is None:
            self.rects_to_draw = [self.fullscreen.get_rect()]
        else:
            self.rects_to_draw.append(rect)

    def get_background(self):
        light = self.mode == "light"
        key = (self.mode, self.fullscreen.get_size(), self.screen_dimensions)
        cached = self._bg_cache.get(key)
        if cached is None:
            name = "background_light.jpg" if light else "background_dark.jpg"
            bg = resources.load_image(name, self.fullscreen.get_size())
            popup = pygame.transform.smoothscale(bg, self.screen_dimensions)
            darken = pygame.Surface(popup.get_size(), pygame.SRCALPHA)
            darken.fill((130, 60, 0, 100 if light else 80))
            popup.blit(darken, (0, 0))
            cached = self._bg_cache[key] = (bg, popup)
        self.bg_image, self.popup_image = cached
        if light:
            self.text_col = "#300000"
            self.border_col = "#110049"
            self.player_cols = ["#1C0074", "#920000", "#006600", "#740077"]
        else:
            self.text_col = "#FFE4B3"
            self.border_col = "#007CCF"
            self.player_cols = ["#0096F0", "red", "#00A43E", "#AF4CF2"]
        self.mark_dirty()

    def update_pointer(self):
        """Read the mouse once per frame, in screen_dimensions coordinates."""
        x_full, y_full = pygame.mouse.get_pos()
        fw, fh = self.fullscreen.get_size()
        sw, sh = self.screen_dimensions
        self.pointer_pos = (x_full * sw / fw, y_full * sh / fh)
        self.pointer_visible = pygame.mouse.get_visible()


game_state = GameState()
game_state.save()


def get_event_pos(page, event):
    """Scaled pointer position for mouse/finger events (tracks active fingers on the page)."""
    if event.type == pygame.MULTIGESTURE:
        return next(iter(page.active_finger.values()), None)  # may arrive after the last finger-up
    if event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION):
        pos = event.pos
        event.finger_id = "mouse"
    elif event.type in (pygame.FINGERDOWN, pygame.FINGERUP, pygame.FINGERMOTION):
        sw, sh = game_state.fullscreen.get_size()
        pos = event.pos = (int(event.x * sw), int(event.y * sh))
    else:
        return None
    page.active_finger[event.finger_id] = pos
    if event.type in (pygame.MOUSEBUTTONUP, pygame.FINGERUP):
        if event.finger_id == next(iter(page.active_finger)):
            page.active_finger = {}
        else:
            page.active_finger.pop(event.finger_id)
    else:
        event.finger_id = next(iter(page.active_finger))
        pos = page.active_finger[event.finger_id]
    return _scale_pos(pos)


def _scale_pos(pos):
    try:
        x_full, y_full = pos
        x = x_full * game_state.screen_dimensions[0] / game_state.fullscreen.get_width()
        y = y_full * game_state.screen_dimensions[1] / game_state.fullscreen.get_height()
        return (x, y)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def equal_top_left_ratio(side, ratio_from_known_side, menu_button=False):
    """Ratios (from_left, from_top) that give the same pixel distance from both edges."""
    (sw, sh) = game_state.screen_dimensions
    if side == "top":
        ratio_from_top = ratio_from_known_side
        ratio_from_left = ratio_from_top * sh / sw
    else:
        ratio_from_left = ratio_from_known_side
        ratio_from_top = ratio_from_left * sw / sh
    if menu_button and sys.platform.startswith("linux"):
        ratio_from_top *= 1.6
    return (ratio_from_left, ratio_from_top)


def corner_ratio(sw, sh, land=0.15, port=0.15):
    """Top-left corner position used by back/menu buttons."""
    ratio_from_top = land if game_state.landscape else port * sw / sh
    return equal_top_left_ratio("top", ratio_from_top, menu_button=True)


def create_octagon_mask(rect, cut_size):
    x, y, width, height = rect
    cut_size = min(cut_size, width / 2, height / 2)
    return [
        (x + cut_size, y),
        (x + width - cut_size, y),
        (x + width, y + cut_size),
        (x + width, y + height - cut_size),
        (x + width - cut_size, y + height),
        (x + cut_size, y + height),
        (x, y + height - cut_size),
        (x, y + cut_size),
    ]


def crop_image_to_octagon(image, rect, cut_size, border_colour=None, border_thickness=0, colour=None):
    mask_surface = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
    mask_surface.fill((0, 0, 0, 0))
    octagon_points = create_octagon_mask((0, 0, rect[2], rect[3]), cut_size)
    pygame.draw.polygon(mask_surface, (255, 255, 255, 200 if colour else 255), octagon_points)

    cropped_image = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
    cropped_image.blit(image, (0, 0), rect)
    cropped_image.blit(mask_surface, (0, 0), None, pygame.BLEND_RGBA_MULT)

    border_surface = pygame.Surface((rect[2] + border_thickness * 2, rect[3] + border_thickness * 2), pygame.SRCALPHA)
    border_surface.fill((0, 0, 0, 0))
    octagon_points = create_octagon_mask(
        (0, 0, rect[2] + border_thickness * 2, rect[3] + border_thickness * 2),
        cut_size + border_thickness // 2,
    )
    pygame.draw.polygon(border_surface, border_colour, octagon_points)
    border_surface.blit(cropped_image, (border_thickness, border_thickness))
    return border_surface


def _cell_empty(cell):
    return cell is None or cell == "-"


def wall_tile_score(cells, row, col, exact=True):
    """Score for a tile just placed at (row, col) of a 5x5 wall (empty cell: None or "-").
    exact=True is the real Azul rule; exact=False is the legacy AI rule (always h+v-1)."""
    h = 1
    c = col - 1
    while c >= 0 and not _cell_empty(cells[row][c]):
        h += 1
        c -= 1
    c = col + 1
    while c < 5 and not _cell_empty(cells[row][c]):
        h += 1
        c += 1
    v = 1
    r = row - 1
    while r >= 0 and not _cell_empty(cells[r][col]):
        v += 1
        r -= 1
    r = row + 1
    while r < 5 and not _cell_empty(cells[r][col]):
        v += 1
        r += 1
    if exact and h > 1 and v > 1:
        return h + v
    return h + v - 1


# =====================================================================
# B. UI
# =====================================================================

_fx_cache = {}
_label_cache = {}  # TextPlateButton artwork: (normal, pressed) per look


def _button_shadow(height, angle):
    key = ("shadow", height, angle)
    surf = _fx_cache.get(key)
    if surf is None:
        shadow = pygame.Surface((height, height), pygame.SRCALPHA)
        pygame.draw.rect(shadow, (0, 0, 0, 150), shadow.get_rect(), border_radius=height // 8)
        surf = _cache_put(_fx_cache, key, pygame.transform.rotate(shadow, angle), 200)
    return surf


def _button_glow(height, angle):
    key = ("glow", height, angle)
    surf = _fx_cache.get(key)
    if surf is None:
        glow_size = int(height + math.sqrt(height))
        glow = pygame.Surface((glow_size, glow_size), pygame.SRCALPHA)
        pygame.draw.rect(glow, (255, 255, 0, 255), glow.get_rect(), border_radius=glow_size // 7)
        surf = _cache_put(_fx_cache, key, pygame.transform.rotate(glow, angle), 200)
    return surf


class UIButton:
    def __init__(self, pos_ratio, height_ratio, image, clicked_image=None, angle=None,
                 callback=noop, visible=True):
        self.pos_ratio = pos_ratio
        self.height_ratio = height_ratio
        self.callback = callback
        self.base_image = image
        self.base_clicked = clicked_image if clicked_image else image
        self.angle = angle if angle is not None else random.randint(-12, 12)
        self.visible = visible
        self.disabled = clicked_image is None
        self.show_glow = False
        self.always_show_glow = False
        self.pressed = False
        self.build()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        height = int(game_state.unit * self.height_ratio)
        cx, cy = int(sw * self.pos_ratio[0]), int(sh * self.pos_ratio[1])
        self.image = resources.load_image(self.base_image, (height, height), self.angle)
        self.clicked_image = resources.load_image(self.base_clicked, (height, height), self.angle)
        self.shown_image = self.image
        self.rect = self.image.get_rect(center=(cx, cy))
        self.rotated_shadow = _button_shadow(height, self.angle)
        self.shadow_offset = (int(self.rect.x + self.rect.width * 0.05),
                              int(self.rect.y + self.rect.height * 0.05))
        self.rotated_glow = _button_glow(height, self.angle)
        self.glow_offset = (self.rect.centerx - self.rotated_glow.get_width() // 2,
                            self.rect.centery - self.rotated_glow.get_height() // 2)

    def handle_event(self, event):
        if not self.visible:
            return
        before_show_glow = self.show_glow
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN) and self.rect.collidepoint(event.scaled_pos):
            self.shown_image = self.clicked_image
            self.pressed = True
        elif event.type in (pygame.MOUSEBUTTONUP, pygame.FINGERUP):
            self.shown_image = self.image
            self.show_glow = False
            if self.pressed and self.rect.collidepoint(event.scaled_pos):
                self.callback()
            self.pressed = False
        elif event.type in (pygame.MOUSEMOTION, pygame.FINGERMOTION):
            if not self.rect.collidepoint(event.scaled_pos):
                self.shown_image = self.image
                self.show_glow = False
        if event.type in (pygame.MOUSEMOTION, pygame.FINGERMOTION) and \
                (before_show_glow != self.show_glow or self.rect.collidepoint(event.scaled_pos)):
            game_state.mark_dirty(self.rotated_glow.get_rect(topleft=self.glow_offset))

    def draw(self, surface):
        if not self.visible:
            return
        surface.blit(self.rotated_shadow, self.shadow_offset)
        self.show_glow = (self.rect.collidepoint(game_state.pointer_pos)
                          and not self.disabled and game_state.pointer_visible)
        if self.show_glow or self.always_show_glow:
            surface.blit(self.rotated_glow, self.glow_offset)
        surface.blit(self.shown_image, self.rect.topleft)


def get_clipboard_text():
    """Clipboard text, or "" if it can't be read. Android via jnius, desktop via pygame.scrap."""
    try:
        if IS_ANDROID:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            context = autoclass("android.content.Context")
            clip = activity.getSystemService(context.CLIPBOARD_SERVICE).getPrimaryClip()
            if clip is not None and clip.getItemCount() > 0:
                return str(clip.getItemAt(0).coerceToText(activity))
            return ""
        pygame.scrap.init()
        text = pygame.scrap.get_text() if hasattr(pygame.scrap, "get_text") else pygame.scrap.get(pygame.SCRAP_TEXT)
        if isinstance(text, bytes):
            text = text.decode("utf-8", "ignore")
        return (text or "").replace("\x00", "")
    except Exception:  # noqa: BLE001 - no clipboard support: paste simply does nothing
        log_once("clipboard not available")
        return ""


def set_clipboard_text(text):
    """Copy text to the clipboard. Returns True on success. Android via jnius, desktop via pygame.scrap."""
    try:
        if IS_ANDROID:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            context = autoclass("android.content.Context")
            clip_data = autoclass("android.content.ClipData")
            string = autoclass("java.lang.String")
            manager = activity.getSystemService(context.CLIPBOARD_SERVICE)
            manager.setPrimaryClip(clip_data.newPlainText(string("AzuGo"), string(text)))
            return True
        pygame.scrap.init()
        if hasattr(pygame.scrap, "put_text"):
            pygame.scrap.put_text(text)
        else:
            pygame.scrap.put(pygame.SCRAP_TEXT, text.encode("utf-8"))
        return True
    except Exception:  # noqa: BLE001 - no clipboard support
        log_once("clipboard not available")
        return False


RETURN_DELAY = 0.1  # seconds a Return key press waits before it ends editing (see UITextInput)


TEXT_SETTLE = 0.05  # seconds typed/pasted text is gathered before it is used (SDL delivers long text in pieces)


class UITextInput:
    """Single-line text box. player: index into game_state.player_names to keep in sync (None = don't).
    max_len / allowed: None means no limit / any character. value is "" while the placeholder shows
    and initial_is_value is False."""

    _editing = None  # the box that last opened the soft keyboard (see _end_edit)

    def __init__(self, rect, colour, initial_text, max_len=None, allowed=None, upper=False,
                 initial_is_value=True, player=None):
        self.ratio_rect = rect
        self.initial_text = initial_text
        self.text = initial_text
        self.colour = colour
        self.max_len = max_len
        self.allowed = allowed
        self.upper = upper
        self.initial_is_value = initial_is_value
        self.player = player
        self.active = False
        self._return_wait = None  # seconds until a pending Return key press ends editing
        self._pending = ""        # text received but not yet inserted
        self._pending_age = 0.0
        self.cached_octagon = {}
        self.build()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.rect = pygame.Rect(int(self.ratio_rect[0] * sw), int(self.ratio_rect[1] * sh),
                                int(self.ratio_rect[2] * sw), int(self.ratio_rect[3] * sh))
        self.font = resources.font(int(self.rect.height * 0.7))
        while self.text and self.font.size(self.text)[0] >= self.rect.width * 0.95:
            self.text = self.text[:-1]
        self.rendered_text = self.font.render(self.text, True, game_state.text_col)
        unit = game_state.unit
        cut_size = int(unit * 0.025)
        border_radius = int(unit * 0.015)
        region = game_state.popup_image
        self.cached_octagon[False] = crop_image_to_octagon(
            region, self.rect, cut_size, self.colour, border_radius, colour=False)
        self.cached_octagon[True] = crop_image_to_octagon(
            region, self.rect, cut_size, self.colour, border_radius, colour=True)
        self.border_radius = border_radius

    @property
    def value(self):
        if self.text == self.initial_text and not self.initial_is_value:
            return ""
        return self.text

    def _refresh(self):
        self.rendered_text = self.font.render(self.text, True, game_state.text_col)
        if self.player is not None:
            game_state.player_names[self.player] = self.text
        game_state.mark_dirty(self.rect)

    def _clean(self, text):
        """Keep only characters this box accepts (upper-cased if upper)."""
        out = []
        for ch in text:
            ch = ch.upper() if self.upper else ch
            if ch.isprintable() and (self.allowed is None or ch in self.allowed):
                out.append(ch)
        return "".join(out)

    def _tokens(self, text):
        """Words of the text (links removed) that are exactly max_len characters once cleaned, none dropped."""
        text = re.sub(r"https?://\S+", " ", text)  # a shared link's words must not pass for the code
        words = [w for w in re.split(r"[^0-9A-Za-z]+", text) if len(w) == self.max_len]
        return [w for w in map(self._clean, words) if len(w) == self.max_len]

    def _fit_width(self):
        while self.text and self.font.size(self.text)[0] >= self.rect.width * 0.9:
            self.text = self.text[:-1]

    def insert_text(self, raw):
        """Typed or pasted text. If it is too long for max_len, look for a token of exactly max_len characters
        (the last word of that length wins: shared messages end with the code) and use that instead; otherwise truncate."""
        cleaned = self._clean(raw)
        if self.max_len is not None and len(cleaned) > self.max_len:
            codes = self._tokens(raw)
            if codes:
                self.text = codes[-1]
                self._fit_width()
                return
        for ch in cleaned:
            if self.max_len is None or len(self.text) < self.max_len:
                self.text += ch
        self._fit_width()

    def handle_event(self, event):
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
            self._flush_pending()
            hit = self.rect.collidepoint(event.scaled_pos)
            self._return_wait = None
            if hit:
                pygame.key.start_text_input()
                UITextInput._editing = self
                if self.text == self.initial_text:
                    self.text = ""
            elif self.active:
                self._end_edit()  # tapped away: close the keyboard too
            elif self.text == "":
                self.text = self.initial_text
            self.active = hit
            self._refresh()
        elif event.type == pygame.KEYDOWN and self.active:
            ctrl = event.mod & (pygame.KMOD_CTRL | pygame.KMOD_META)
            if (event.key == pygame.K_v and ctrl) or (event.key == pygame.K_INSERT and event.mod & pygame.KMOD_SHIFT):
                self.insert_text(get_clipboard_text())
            elif event.key == pygame.K_BACKSPACE:
                self.text = self.text[:-1]
            elif event.key == pygame.K_RETURN:
                # Not acted on at once: on Android, SDL turns every newline in committed (pasted) text into a
                # Return key press that arrives just before the text itself. update() ends editing only if no
                # text follows.
                self._return_wait = RETURN_DELAY
            self._refresh()
        elif event.type == pygame.TEXTINPUT and self.active:
            # typed characters, and on Android also text committed from the keyboard's clipboard suggestion
            self._return_wait = None  # the Return key press was part of this text, not the user finishing
            # SDL hands text over in pieces of at most 31 bytes, so a long paste arrives as several events:
            # gather them and insert once (update), or the code could be split across two pieces
            self._pending += event.text
            self._pending_age = 0.0

    def _end_edit(self):
        """Stop editing and close the soft keyboard. Only the box that opened the keyboard closes it, so tapping
        from one box straight into another (whichever order they handle the tap in) keeps it open."""
        self.active = False
        if UITextInput._editing is self:
            UITextInput._editing = None
            pygame.key.stop_text_input()
        if self.text == "":
            self.text = self.initial_text
        self._refresh()

    def _flush_pending(self):
        if self._pending:
            raw, self._pending = self._pending, ""
            self.insert_text(raw)
            self._refresh()
            if len(raw) > 1 and self.max_len is not None and len(self.text) >= self.max_len:
                self._end_edit()  # a paste filled the box: nothing more to type

    def update(self, dt):
        if self._pending:
            self._pending_age += dt
            if self._pending_age >= TEXT_SETTLE:
                self._flush_pending()
        if self._return_wait is not None:
            self._return_wait -= dt
            if self._return_wait <= 0:
                self._return_wait = None
                self._end_edit()

    def draw(self, surface):
        surface.blit(self.cached_octagon[self.active],
                     (self.rect.x - self.border_radius, self.rect.y - self.border_radius))
        surface.blit(self.rendered_text, self.rendered_text.get_rect(center=self.rect.center))


class UIImage:
    def __init__(self, image_path, pos_ratio, height_ratio):
        self.path = image_path
        self.original_image = resources.load_image(image_path)
        self.height_ratio = height_ratio
        self.pos_ratio = pos_ratio
        self.build()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        # NB: deliberately not game_state.unit - this formula differs slightly
        if game_state.landscape:
            height = min(int(sh * self.height_ratio), int(sw * self.height_ratio) // 2)
        else:
            height = int(min(sw, sh * PORTRAIT_MAX_WIDTH_RATIO) * self.height_ratio)
        width = int(self.original_image.get_width() * (height / self.original_image.get_height()))
        self.image = resources.load_image(self.path, (width, height))
        self.rect = self.image.get_rect(center=(int(sw * self.pos_ratio[0]), int(sh * self.pos_ratio[1])))

    def draw(self, surface):
        surface.blit(self.image, self.rect.topleft)


class UIText:
    def __init__(self, message, pos_ratio, size_ratio, color=None):
        self.message = message
        self.pos_ratio = pos_ratio
        self.size_ratio = size_ratio
        self.colour = color if color else game_state.text_col
        self.build()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.font_size = int(game_state.unit * self.size_ratio)
        self.font = resources.font(self.font_size)
        self.rendered_text = self.font.render(self.message, True, self.colour)
        self.rect = self.rendered_text.get_rect(center=(sw * self.pos_ratio[0], sh * self.pos_ratio[1]))

    def set_message(self, message):
        self.message = message
        self.build()

    def draw(self, surface):
        surface.blit(self.rendered_text, self.rect.topleft)


# TextPlateButton glow: pad/grow are fractions of the font size; each level is (blur divisor, alpha 0-255).
# A bigger divisor means a wider, softer halo; grow thickens the glow source (brighter near the letters).
GLOW_PAD = 1
GLOW_GROW = 0.2
GLOW_LEVELS = ((2, 155), (12, 255))
PRESSED_DIM = 150  # 0-255 brightness multiplier for the whole button while pressed

def fit_ratio(message, ratio, max_width):
    """size_ratio for message, shrunk if needed so it is at most max_width pixels wide."""
    width = resources.font(int(game_state.unit * ratio)).size(message)[0]
    return min(ratio, ratio * max_width / width) if width else ratio


class TextPlateButton(UIButton):
    """A button whose artwork is an existing tile image with a text label drawn on it."""

    def __init__(self, label, pos_ratio, height_ratio, angle=None, callback=noop, visible=True,
                 plate="blue_tile.png", text_size=0.28, line_spacing=0.9):
        self.label = label
        self.text_size = text_size        # font size as a fraction of the button height (shrinks to fit the tile)
        self.line_spacing = line_spacing  # multiplier on the font's line height; one line per word
        super().__init__(pos_ratio, height_ratio, plate, plate, angle, callback, visible)

    def build(self):
        super().build()
        base = int(game_state.unit * self.height_ratio)
        key = (self.base_image, base, self.angle, self.label, self.text_size, self.line_spacing)
        looks = _label_cache.get(key)
        if looks is None:
            image = self._with_label(self.image, base)
            clicked = image.copy()  # same artwork, dimmed (tile, text and glow); alpha is untouched
            clicked.fill((PRESSED_DIM, PRESSED_DIM, PRESSED_DIM, 255), special_flags=pygame.BLEND_RGBA_MULT)
            looks = _cache_put(_label_cache, key, (image, clicked), 200)
        self.image, self.clicked_image = looks
        self.shown_image = self.image

    def handle_event(self, event):
        super().handle_event(event)
        # UIButton only marks itself dirty on mouse motion, so a press/release would swap the image
        # without the screen being redrawn
        if self.visible and event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP,
                                           pygame.FINGERDOWN, pygame.FINGERUP):
            game_state.mark_dirty(self.rotated_glow.get_rect(topleft=self.glow_offset))

    def _with_label(self, surface, base):
        words = self.label.split()
        lines = words if len(words) > 1 else [self.label]
        glow_colour = (255, 255, 255)
        size = max(8, int(base * self.text_size))
        while True:
            font = resources.font(size)
            parts = [font.render(line, True, (0, 0, 0)) for line in lines]
            width = max(p.get_width() for p in parts)
            step = int(parts[0].get_height() * self.line_spacing)
            height = step * (len(parts) - 1) + parts[-1].get_height()
            if (width <= base * 0.84 and height <= base * 0.9) or size <= 8:
                break
            size -= 2
        pad = max(6, int(size * GLOW_PAD))
        label = pygame.Surface((width + pad * 2, height + pad * 2), pygame.SRCALPHA)
        glow = pygame.Surface(label.get_size(), pygame.SRCALPHA)
        spread = max(1, int(size * GLOW_GROW))
        y = pad
        for line, part in zip(lines, parts):
            x = pad + (width - part.get_width()) // 2
            mask = font.render(line, True, glow_colour)
            for k in range(8):  # thicken the glow source so the blur has something to spread
                angle = k * math.pi / 4
                glow.blit(mask, (x + spread * math.cos(angle), y + spread * math.sin(angle)))
            glow.blit(mask, (x, y))
            label.blit(part, (x, y))
            y += step
        # blurs of increasing radius stacked together give a long, gradual falloff
        final = pygame.Surface(label.get_size(), pygame.SRCALPHA)
        for divisor, strength in GLOW_LEVELS:
            small = pygame.transform.smoothscale(
                glow, (max(1, glow.get_width() // divisor), max(1, glow.get_height() // divisor)))
            layer = pygame.transform.smoothscale(small, glow.get_size())
            layer.set_alpha(strength)
            final.blit(layer, (0, 0))
        final.blit(label, (0, 0))
        label = final
        label = pygame.transform.rotate(label, self.angle)
        result = surface.copy()
        result.blit(label, label.get_rect(center=result.get_rect().center))
        clip = surface.copy()  # white with the tile's own alpha: keeps the glow inside the tile's outline
        clip.fill((255, 255, 255, 0), special_flags=pygame.BLEND_RGB_ADD)
        result.blit(clip, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
        return result


def art_button(name, label, plate, pos_ratio, size_ratio, callback, angle=None):
    """<name>.png / <name>_clicked.png if both exist, otherwise a labelled tile."""
    if angle is None:
        angle = random.randint(-12, 12)
    if (resources_path / f"{name}.png").exists() and (resources_path / f"{name}_clicked.png").exists():
        return UIButton(pos_ratio, size_ratio, f"{name}.png", f"{name}_clicked.png", angle, callback)
    return TextPlateButton(label, pos_ratio, size_ratio, angle, callback, plate=plate)


def show(s):
    s.visible = True
    _mark_sprite_dirty(s)


def hide(s):
    s.visible = False
    _mark_sprite_dirty(s)


def _mark_sprite_dirty(s):
    if hasattr(s, "rotated_glow"):
        game_state.mark_dirty(s.rotated_glow.get_rect(topleft=s.glow_offset))
    else:
        game_state.mark_dirty(s.rect)


def snap(s, final_pos, final_size=None):
    """Instantly place a sprite (Tile/GameBoard) at final_pos with width final_size."""
    game_state.mark_dirty(getattr(s, "extended_rect", s.rect))
    final_tile_size = s.tile_size * (final_size / s.rect.width) if final_size else None
    s.build(final_pos, final_tile_size)
    game_state.mark_dirty(getattr(s, "extended_rect", s.rect))
    for text in getattr(s, "texts", ()):
        text.update(0)
        game_state.mark_dirty(text.rect)


def move(s, final_pos, final_size, speed=None):
    """Start an animated move; Tile/GameBoard.update advances it."""
    (sw, sh) = game_state.screen_dimensions
    s.start_pos = s.rect.center
    s.start_size = s.rect.width
    s.end_pos = final_pos
    s.end_size = final_size
    xdist = s.end_pos[0] - s.start_pos[0]
    ydist = s.end_pos[1] - s.start_pos[1]
    dist = (math.sqrt(xdist ** 2 + ydist ** 2) / max(sw, sh)) * 600
    if dist > 0:
        s.animating = True
        s.anim_time = 0
        s.anim_duration = dist / speed if speed else (dist ** 0.25) / 7
    else:
        s.animating = False


def _advance_animation(s, dt):
    s.anim_time += dt
    t = min(s.anim_time / s.anim_duration, 1.0)
    new_x = s.start_pos[0] + (s.end_pos[0] - s.start_pos[0]) * t
    new_y = s.start_pos[1] + (s.end_pos[1] - s.start_pos[1]) * t
    new_width = int(s.start_size + (s.end_size - s.start_size) * t)
    snap(s, (new_x, new_y), new_width)
    if t >= 1.0:
        s.animating = False


# =====================================================================
# C. PAGES AND SCENES
# =====================================================================

class Page:
    def __init__(self, prev_page=None):
        self.prev_page = prev_page
        self.buttons = []
        self.text_inputs = []
        self.titles = []
        self.texts = []
        self.sprites = []
        self.popups = []
        self.modal = None  # a Popup drawn on top of everything; while visible it gets every event
        self.active_finger = {}
        self.needs_build = False
        self._screen = None
        self.build()

    @property
    def screen(self):
        """Off-screen surface, only needed if the display size differs from screen_dimensions."""
        size = tuple(game_state.screen_dimensions)
        if self._screen is None or self._screen.get_size() != size:
            self._screen = pygame.Surface(size, pygame.SRCALPHA)
        return self._screen

    def handle_event(self, event):
        pygame.mouse.set_visible(True)
        event.scaled_pos = get_event_pos(self, event)
        if not (event.type == pygame.FINGERUP and IS_DESKTOP_WINDOWS):
            if self.modal is not None and self.modal.visible:  # nothing underneath gets events
                self.modal.handle_event(event)
            else:
                for button in list(self.buttons):
                    button.handle_event(event)
                for input_box in list(self.text_inputs):
                    input_box.handle_event(event)
                self.handle_world_event(event)
                for popup in list(self.popups):
                    popup.handle_event(event)
        if event.type == pygame.FINGERUP:
            pygame.mouse.set_visible(False)

    def handle_world_event(self, event):
        """Hook for game sprites (GamePage: drag and drop)."""

    def angle_picker(self, change_angles, spread=10):
        """Returns angle_for(i): button i's current angle when change_angles is False (a rebuild that
        keeps the look), else a random one. Call before clearing self.buttons."""
        old = None if change_angles else [button.angle for button in self.buttons]
        return lambda i: old[i] if old and i < len(old) else random.randint(-spread, spread)

    def build(self):
        game_state.get_background()
        for group in (self.buttons, self.text_inputs, self.titles, self.texts, self.sprites, self.popups,
                      [self.modal] if self.modal else []):
            for item in list(group):
                item.build()
        self.needs_build = False
        game_state.mark_dirty()

    def update(self, dt):
        game_state.update_pointer()
        for input_box in self.text_inputs:
            input_box.update(dt)
        for sprite in self.sprites:
            sprite.update(dt)

    def draw_overlay(self, surface):
        """Hook drawn after sprites, before popups (GamePage: dragged tiles)."""

    def draw(self, surface, clip=None, clear=False):
        if clip is not None:
            surface.set_clip(clip)
        if clear:
            surface.fill((0, 0, 0, 0))
        for sprite in self.sprites:
            sprite.draw(surface)
        self.draw_overlay(surface)
        for popup in self.popups:
            popup.draw(surface)
        for button in self.buttons:
            button.draw(surface)
        for input_box in self.text_inputs:
            input_box.draw(surface)
        for title in self.titles:
            title.draw(surface)
        for text in self.texts:
            text.draw(surface)
        if self.modal is not None:
            self.modal.draw(surface)
        if clip is not None:
            surface.set_clip(None)


def back_button(sw, sh, callback, size_ratio=0.15, angle=None):
    return UIButton(corner_ratio(sw, sh), size_ratio, "previous.png", "previous_clicked.png",
                    angle=angle, callback=callback)


_scene_factories = {}


def register_scene(name, factory, mode="always"):
    """mode "always": recreated on every visit. mode "once": created on first visit and kept."""
    _scene_factories[name] = (factory, mode)


def _continue_or_new(kind):
    existing = game_state.scenes.get(kind)
    count = getattr(game_state, f"{kind}_number_of_players")
    if existing is not None and count == len(existing.game_board_coords):
        game_state.scenes[f"{kind}_continue_game"] = ContinueGame(kind)
        return f"{kind}_continue_game"
    return f"{kind}_num_players"


def switch_scene(scene_name):
    scenes = game_state.scenes
    if scene_name in ("single_player_continue_game", "multiplayer_continue_game"):
        scene_name = _continue_or_new(scene_name[:-len("_continue_game")])

    if scene_name in ("single_player_num_players", "multiplayer_num_players"):
        kind = scene_name[:-len("_num_players")]
        scenes[scene_name] = NumOfPlayers(kind)
        scenes.pop(kind, None)
    elif scene_name == "input_players":
        scenes[scene_name] = PlayerNames()
    elif scene_name in _scene_factories:
        factory, mode = _scene_factories[scene_name]
        if mode == "always" or scene_name not in scenes:
            scenes[scene_name] = factory()
        if scene_name == "settings":
            scenes[scene_name].prev_page = game_state.current_scene

    scene = scenes.get(scene_name)
    if scene is None:
        log_once(f"switch_scene: scene '{scene_name}' is not registered")
        return
    if scene.needs_build:
        scene.build()
    game_state.current_scene = scene_name
    game_state.mark_dirty()
    pygame.key.stop_text_input()
    scene.active_finger = {}


def handle_resize(width, height):
    """Windows only: resize the display, rebuild the current scene now and the rest on switch."""
    game_state.set_screen(width, height)
    for scene in game_state.scenes.values():
        scene.needs_build = True
    current = game_state.scenes.get(game_state.current_scene)
    if current is not None:
        current.build()


def _back_scene(next_page):
    """Multiplayer sub-pages go back to the Local/Online hub; single player goes to the menu."""
    return "multiplayer_mode" if next_page == "multiplayer" else "menu"


class NumOfPlayers(Page):
    def __init__(self, next_page):
        self.next_page = next_page
        super().__init__()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.create_texts(sw, sh)
        self.create_buttons(sw, sh)
        super().build()

    def create_buttons(self, sw, sh):
        self.buttons.clear()
        size_ratio = 0.26
        start_y = 0.6
        suffix = "_com" if self.next_page == "single_player" else ""
        labels_callbacks = [
            (f"{word}_players{suffix}.png", f"{word}_players{suffix}_clicked.png",
             lambda n=n: self.choose_number_of_players(n))
            for word, n in (("two", 2), ("three", 3), ("four", 4))
        ]
        if game_state.landscape:
            pos_ratios = [(0.5 + (i - 1) * (size_ratio * 0.8), start_y) for i in range(3)]
        else:
            pos_ratios = [(0.5, 0.4), (0.5, 0.6), (0.5, 0.8)]
        for (image_path, clicked_image_path, callback), pos_ratio in zip(labels_callbacks, pos_ratios):
            angle = random.randint(-12, 12)
            self.buttons.append(UIButton(pos_ratio, size_ratio, image_path, clicked_image_path, angle, callback))
        self.buttons.append(back_button(sw, sh, lambda: switch_scene(_back_scene(self.next_page))))

    def create_texts(self, sw, sh):
        self.texts.clear()
        title_coord = (0.5, 0.25) if game_state.landscape else (0.5, 0.23)
        text_size = 0.12 if game_state.landscape else 0.105
        self.texts.append(UIText("How Many Players?", title_coord, text_size))

    def choose_number_of_players(self, number):
        if self.next_page == "single_player":
            game_state.single_player_number_of_players = number
            switch_scene("single_player")
        else:
            game_state.multiplayer_number_of_players = number
            switch_scene("input_players")


class ContinueGame(Page):
    def __init__(self, next_page):
        self.next_page = next_page
        super().__init__()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.create_texts(sw, sh)
        self.create_buttons(sw, sh)
        super().build()

    def create_buttons(self, sw, sh):
        self.buttons.clear()
        size_ratio = 0.27
        start_y = 0.6
        # (label, plate, callback)
        options = [("Continue", "green_tile.png", lambda: self.choose_new_game(False)),
                ("New Game", "purple_tile.png", lambda: self.choose_new_game(True))]
        if game_state.landscape:
            pos_ratios = [(0.5 + (i - 0.5) * (size_ratio * 0.8), start_y) for i in range(2)]
        else:
            pos_ratios = [(0.5, 0.52), (0.5, 0.72)]
        for (label, plate, callback), pos_ratio in zip(options, pos_ratios):
            angle = random.randint(-12, 12)
            self.buttons.append(TextPlateButton(label, pos_ratio, size_ratio, angle, callback, plate=plate,
                                                text_size=0.28, line_spacing=0.9))
        self.buttons.append(back_button(sw, sh, lambda: switch_scene(_back_scene(self.next_page))))


    def create_texts(self, sw, sh):
        self.texts.clear()
        count = len(game_state.scenes[self.next_page].game_board_coords)
        if game_state.landscape:
            text_size = 0.12
            texts = [UIText("You have an existing", (0.5, 0.2), text_size),
                     UIText(f"{count} player game. Continue?", (0.5, 0.3), text_size)]
        else:
            text_size = 0.09
            texts = [UIText("You have an existing", (0.5, 0.23), text_size),
                     UIText(f"{count} player game.", (0.5, 0.28), text_size),
                     UIText("Continue?", (0.5, 0.35), text_size*1.1)]
        self.texts.extend(texts)

    def choose_new_game(self, new_game):
        if new_game:
            switch_scene(f"{self.next_page}_num_players")
            game_state.scenes.pop(self.next_page, None)
        else:
            switch_scene(self.next_page)


class PlayerNames(Page):
    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.create_inputs(sw, sh)
        self.create_buttons(sw, sh)
        self.create_texts(sw, sh)
        super().build()

    def create_inputs(self, sw, sh):
        self.text_inputs.clear()
        n = game_state.multiplayer_number_of_players
        if game_state.landscape:
            if n == 2:
                coords = [(0.31, 0.5), (0.69, 0.5)]
            elif n == 3:
                coords = [(0.31, 0.45), (0.69, 0.45), (0.5, 0.65)]
            else:
                coords = [(0.31, 0.4), (0.69, 0.4), (0.31, 0.6), (0.69, 0.6)]
            width_ratio, height_ratio = 0.35, 0.15
        else:
            coords = [(0.5, 0.3), (0.5, 0.41), (0.5, 0.52), (0.5, 0.63)][:n]
            width_ratio, height_ratio = 0.675, 0.0825
        rects = [(cx - width_ratio / 2, cy - height_ratio / 2, width_ratio, height_ratio) for (cx, cy) in coords]
        self.inputs = [UITextInput(rect, game_state.player_cols[i], game_state.player_names[i], player=i)
                       for i, rect in enumerate(rects)]
        self.text_inputs.extend(self.inputs)

    def create_buttons(self, sw, sh):
        self.buttons.clear()
        self.buttons.append(back_button(sw, sh, lambda: switch_scene("multiplayer_num_players")))
        ratio_from_top = 0.15 if game_state.landscape else 0.12
        top_left = equal_top_left_ratio("top", ratio_from_top, menu_button=True)
        pos_ratio = (1 - top_left[0], 1 - top_left[1])
        size_ratio = 0.2 if game_state.landscape else 0.23
        self.buttons.append(UIButton(pos_ratio, size_ratio, "next.png", "next_clicked.png",
                                     callback=lambda: switch_scene("multiplayer")))

    def create_texts(self, sw, sh):
        self.texts.clear()
        text_size = 0.12 if game_state.landscape else 0.1
        self.texts.append(UIText("Enter Player Names", (0.5, 0.2), text_size))


# =====================================================================
# D. BOARD, POPUPS, GAME PAGE
# =====================================================================

class TileGroup:
    """Insertion-ordered container with pygame Group semantics:
    add is idempotent (keeps position), remove is silent if absent."""
    __slots__ = ("_items",)

    def __init__(self):
        self._items = {}

    def add(self, *tiles):
        for tile in tiles:
            self._items.setdefault(tile, None)

    def remove(self, *tiles):
        for tile in tiles:
            self._items.pop(tile, None)

    def sprites(self):
        return list(self._items)

    def first(self):
        return next(iter(self._items))

    def empty(self):
        self._items.clear()

    def __iter__(self):
        return iter(list(self._items))

    def __len__(self):
        return len(self._items)

    def __contains__(self, tile):
        return tile in self._items

    def __bool__(self):
        return bool(self._items)


def _cache_put(cache, key, value, limit):
    if len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value
    return value


_tile_images = {}
_tile_glows = {}
_board_images = {}


class Tile:
    def __init__(self, parent, idx, colour):
        self.parent = parent
        self.idx = idx
        self.colour = colour
        self.original_image = resources.load_image(f"{colour}_tile.png")
        self.size = None
        self.image = None
        self.visible = False
        self.show_glow = False
        self.animating = False
        self.build()

    def build(self, new_pos=None, new_tile_size=None):
        size = int(new_tile_size if new_tile_size else self.parent.tile_size)
        self.tile_size = size
        self.pos = new_pos if new_pos else self.parent.tile_coords[self.idx - 1]
        if size != self.size or self.image is None:  # translation-only when size is unchanged
            self.size = size
            key = (self.colour, size)
            image = _tile_images.get(key)
            if image is None:
                image = _cache_put(_tile_images, key, pygame.transform.smoothscale(
                    self.original_image, (size, size)), 400)
            self.image = image
            glow_size = int(size * 1.4)
            glow = _tile_glows.get(glow_size)
            if glow is None:
                glow = pygame.Surface((glow_size, glow_size), pygame.SRCALPHA)
                glow.fill((255, 255, 0, 255))
                glow = _cache_put(_tile_glows, glow_size, glow, 400)
            self.glow = glow
        self.rect = self.image.get_rect(center=self.pos)
        self.glow_offset = (self.rect.centerx - self.glow.get_width() // 2,
                            self.rect.centery - self.glow.get_height() // 2)

    def draw(self, surface):
        if self.visible:
            if self.show_glow:
                surface.blit(self.glow, self.glow_offset)
            surface.blit(self.image, self.rect.topleft)

    def update(self, dt):
        if self.animating:
            _advance_animation(self, dt)


class Factory:
    def __init__(self, parent, idx):
        self.parent = parent
        self.idx = idx
        self.tiles = TileGroup()
        self.started = False
        self.animating = False
        self.tiles_timer = 0
        self.build()
        self.populate()
        self.visible = True

    def _scaled_tile_size(self, new_tile_size):
        return int(new_tile_size if new_tile_size else self.parent.tile_size) * 30 / (21 + self.parent.num_of_factories)

    def build(self, new_pos=None, new_tile_size=None):
        self.tile_size = self._scaled_tile_size(new_tile_size)
        self.size = self.tile_size * 2.9
        self.pos = new_pos if new_pos else self.parent.factory_coords[self.idx]
        side = int(self.size)
        self.image = resources.load_image("factory.png", (side, side))
        self.rect = self.image.get_rect(center=self.pos)
        self.generate_tile_coords()
        for tile in self.tiles:
            tile.build()

    def draw(self, surface):
        if self.visible:
            surface.blit(self.image, self.rect.topleft)
            for tile in self.tiles:
                tile.draw(surface)

    def generate_tile_coords(self):
        offset = self.tile_size * 0.525
        x, y = self.pos
        self.tile_coords = [(x - offset, y - offset), (x + offset, y - offset),
                            (x - offset, y + offset), (x + offset, y + offset)]

    def populate(self):
        for i in range(4):
            colour = self.parent.draw_tile()
            if colour is not None:
                self.tiles.add(Tile(self, i, colour))

    def start_animation(self):
        self.started = True
        self.animating = True
        self.tiles_timer = 0

    def update(self, dt):
        if self.animating:
            self.tiles_timer += dt
            latest_tile = int(self.tiles_timer // 0.05)
            for tile in list(self.tiles)[:latest_tile]:
                if not tile.visible:
                    show(tile)
            if latest_tile >= len(self.tiles):
                self.animating = False
        for tile in self.tiles:
            if tile.animating:
                tile.update(dt)


class Pot(Factory):
    def __init__(self, parent, idx=0):
        super().__init__(parent, idx)
        self.image = None

    def build(self, new_pos=None, new_tile_size=None):
        self.tile_size = self._scaled_tile_size(new_tile_size)
        self.pos = new_pos if new_pos else self.parent.factory_coords[self.idx]
        self.generate_tile_coords()
        for tile in self.tiles:
            tile.build()

    def draw(self, surface):
        if self.visible:
            for tile in self.tiles:
                tile.draw(surface)

    def populate(self):
        self.tiles.add(Tile(self, 1, "one"))

    def generate_tile_coords(self):
        tile_size = self.tile_size
        gap = tile_size / 14
        cx, cy = self.pos
        coords = [(cx + x * (gap + tile_size), cy + y * (gap + tile_size))
                  for x in range(-2, 3) for y in range(-2, 3)]
        # three bonus spaces for the worst case
        coords += [(cx + 3 * (gap + tile_size), cy), (cx - 3 * (gap + tile_size), cy),
                   (cx, cy + 3 * (gap + tile_size))]
        self.tile_coords = sorted(coords, key=lambda c: math.sqrt((c[0] - cx) ** 2 + (c[1] - cy) ** 2))


class Tower:
    def __init__(self, parent, idx):
        self.parent = parent
        self.tiles = TileGroup()
        self.idx = idx  # 0 = minus tower
        self.last_tile = None  # scoring state
        self.scored = False
        self.build()

    def build(self, new_pos=None, new_tile_size=None):
        self.tile_size = int(new_tile_size if new_tile_size else self.parent.tile_size)
        self.pos = new_pos if new_pos else self.parent.tower_coords[self.idx]
        tile_size = self.tile_size
        tile_gap = tile_size / 14
        if self.idx != 0:
            tower_height = tile_size
            tower_width = tile_size * self.idx + tile_gap * self.idx
        else:
            tower_height = tile_size * 4 + tile_gap * 12
            tower_width = tile_size * 2 + tile_gap * 4
        self.rect = pygame.Rect(self.pos[0], self.pos[1], tower_width, tower_height)
        self.generate_tile_coords()
        for tile in self.tiles:
            tile.build()

    def draw(self, surface):
        for tile in self.tiles:
            tile.draw(surface)

    def update(self, dt):
        for tile in self.tiles:
            if tile.animating:
                tile.update(dt)

    def generate_tile_coords(self):
        tile_size = self.tile_size
        tile_gap = tile_size / 14
        left, top = self.rect.topleft
        if self.idx != 0:
            left_coords = [left + (tile_size + tile_gap) * i for i in range(self.idx)]
            top_left_coords = list(zip(left_coords, [top] * self.idx))[::-1]
        else:
            lc1 = left
            lc2 = left + tile_gap * 4 + tile_size
            left_coords = [lc1, lc2, lc1, lc2, lc1, lc2, lc1]
            top_coords = [top + (tile_size + tile_gap * 4) / 2 * i for i in range(7)]
            top_left_coords = list(zip(left_coords, top_coords))
        self.tile_coords = [(x + tile_size / 2, y + tile_size / 2) for (x, y) in top_left_coords]

    def can_place(self, tile):
        if self.idx == 0:
            return True
        if self.idx <= len(self.tiles):
            return False
        row = self.parent.grid[self.idx - 1]
        if any(t is not None and t.colour == tile.colour for t in row):
            return False
        if not self.tiles:
            return True
        return self.tiles.first().colour == tile.colour


class Text:
    """Name (idx 1), score (idx 2) and last-added score (idx 3) labels of a GameBoard."""

    def __init__(self, parent, idx):
        self.parent = parent
        self.idx = idx + 1
        self.rect = None
        self.rendered_text = None
        self._key = None
        self.build()
        self.visible = self.idx in (1, 2)

    def build(self, new_pos=None, new_tile_size=None):
        self.tile_size = int(new_tile_size if new_tile_size else self.parent.tile_size)
        self.pos = new_pos if new_pos else self.parent.text_coords[self.idx - 1]
        self._key = None

    def update(self, dt):
        parent = self.parent
        message = parent.text_messages[self.idx - 1]
        size = int(parent.text_sizes[self.idx - 1])
        colour = game_state.player_cols[parent.idx - 1]
        key = (message, size, colour)
        if key != self._key:  # only re-render when something changed
            self._key = key
            self.rendered_text = resources.font(size).render(message, True, colour)
        self.rect = self.rendered_text.get_rect(topright=self.pos)
        if self.idx in (1, 2):
            if self.rect.left > parent.rect.left:
                self.rect.topleft = (parent.rect.left, self.rect.top)
                parent.text_coords[self.idx - 1] = self.rect.topright
        else:
            score_text = parent.texts[1]
            self.rect.topleft = (score_text.rect.right + self.tile_size * 0.3, self.rect.top)
            parent.text_coords[self.idx - 1] = self.rect.topright

    def draw(self, surface):
        if self.visible:
            surface.blit(self.rendered_text, self.rect.topleft)


class GameBoard:
    def __init__(self, parent, idx):
        self.parent = parent
        self.idx = idx
        self.player_pos = idx
        self.image_name = self._image_filename()
        self.original_image = resources.load_image(self.image_name)
        self.score = 0
        self.tile_score = "+0"
        self.towers = []
        self.tiles = TileGroup()
        self.texts = []
        self.grid = [[None] * 5 for _ in range(5)]
        self.visible = True
        self.animating = False
        self.move_made = False
        self.build()
        self.populate()

    def _image_filename(self):
        if game_state.colour_blind == "on":
            return f"game_board_{self.idx}.png"
        return f"game_board_{self.idx}_old.png"

    def reload_image(self):
        """Colour-blind toggle: swap the board artwork."""
        self.image_name = self._image_filename()
        self.original_image = resources.load_image(self.image_name)
        self.build()

    def build(self, new_pos=None, new_tile_size=None):
        self.tile_size = int(new_tile_size if new_tile_size else
                             self.parent.tile_size * self.parent.game_board_sizes[self.player_pos - 1])
        self.pos = new_pos if new_pos else self.parent.game_board_coords[self.player_pos - 1]
        height = self.tile_size * 92 / 14
        width = self.original_image.get_width() * (height / self.original_image.get_height())
        self.size = (int(width), int(height))
        key = (self.image_name, self.size)
        image = _board_images.get(key)
        if image is None:
            image = _cache_put(_board_images, key, pygame.transform.smoothscale(self.original_image, self.size), 16)
        self.image = image
        self.rect = self.image.get_rect(center=self.pos)

        self.generate_towers()
        for tower in self.towers:
            tower.build()
        self.generate_tile_coords()
        for tile in self.tiles:
            tile.build()
        self.generate_texts()
        for text in self.texts:
            text.build()
        self.extended_rect = self.rect.unionall([text.rect for text in self.texts if text.rect is not None])

    def draw(self, surface):
        if self.visible:
            surface.blit(self.image, self.rect.topleft)
            for tower in self.towers:
                tower.draw(surface)
            for tile in self.tiles:
                tile.draw(surface)
            for text in self.texts:
                text.draw(surface)

    def update(self, dt):
        if self.move_made:
            self.move_made = False
            parent = self.parent
            parent.on_move_made()
            if any(len(f.tiles) != 0 for f in parent.factories + [parent.pot]):
                parent.start_next_turn()
            else:
                parent.start_scoring()
        if self.animating:
            _advance_animation(self, dt)
        for tower in self.towers:
            tower.update(dt)
        for tile in self.tiles:
            if tile.animating:
                tile.update(dt)
        for text in self.texts:
            text.update(dt)
        self.extended_rect = self.rect.unionall([text.rect for text in self.texts])

    def populate(self):
        self.towers = [Tower(self, i) for i in range(6)]
        self.texts = [Text(self, i) for i in range(3)]
        for text in self.texts:
            text.update(0)
        self.extended_rect = self.rect.unionall([text.rect for text in self.texts])

    def generate_towers(self):
        tile_size = self.tile_size
        tile_gap = tile_size / 14
        left_anchor = self.rect.left + tile_gap * 3
        top_anchor = self.rect.top + tile_gap * 3
        tower_coords = [
            (left_anchor + (tile_size + tile_gap) * 4, top_anchor),
            (left_anchor + (tile_size + tile_gap) * 3, top_anchor + (tile_size + tile_gap * 4)),
            (left_anchor + (tile_size + tile_gap) * 2, top_anchor + (tile_size + tile_gap * 4) * 2),
            (left_anchor + (tile_size + tile_gap), top_anchor + (tile_size + tile_gap * 4) * 3),
            (left_anchor, top_anchor + (tile_size + tile_gap * 4) * 4)]
        minus_tower_coords = (self.rect.left + tile_size * 10 + tile_gap * 51, self.rect.top + tile_gap * 12)
        self.tower_coords = [minus_tower_coords] + tower_coords

    def generate_tile_coords(self):
        tile_size = self.tile_size
        tile_gap = tile_size / 14
        left_anchor = self.rect.left + tile_size * 5.5 + tile_gap * 21
        top_anchor = self.rect.top + tile_size * 0.5 + tile_gap * 3
        step = tile_size + tile_gap * 4
        self.tile_coords = [(left_anchor + i * step, top_anchor + j * step) for j in range(5) for i in range(5)]

    def generate_texts(self):
        tile_size = self.tile_size
        tile_gap = tile_size / 14
        right_anchor = self.rect.left + tile_size * 4
        top_anchor = self.rect.top - tile_gap * 3
        self.text_coords = [(right_anchor, top_anchor),
                            (right_anchor - tile_size * 2.5, top_anchor + tile_size - tile_gap * 0.7),
                            (right_anchor - tile_size * 1.1, top_anchor + tile_size + tile_gap * 3)]
        self.text_messages = [self.parent.player_names[self.idx - 1], str(self.score), f"{self.tile_score}"]
        self.text_sizes = [self.tile_size * 1.2, self.tile_size * 2, self.tile_size * 1.25]

    def colour_grid(self):
        return [[t.colour if t is not None else "-" for t in row] for row in self.grid]

    def place_tile(self, tile, tile_index):
        """Move a scored tile from its tower onto the wall at tile_index (1..25)."""
        tile.parent.tiles.remove(tile)
        self.tiles.add(tile)
        tile.parent = self
        tile.idx = tile_index
        row, col = divmod(tile_index - 1, 5)
        self.grid[row][col] = tile

    def score_tile(self, location, minus_tower=False, show_tile_score=True):
        """location: (row, col) for a wall tile, or the minus-tower slot number (1..7)."""
        if minus_tower:
            self.tile_score = MINUS_SCORES[location - 1]
            operation = ""
        else:
            row, col = location
            self.tile_score = wall_tile_score(self.grid, row, col)
            operation = "+"
        self.score = max(0, self.score + self.tile_score)
        self.text_messages[1] = str(self.score)
        self.text_messages[2] = f"{operation}{self.tile_score}"
        for text in self.texts:
            text.update(0)
            game_state.mark_dirty(text.rect)
        if show_tile_score:
            show(self.texts[2])


def transfer_tiles(tiles_to_move, source, target, minus_tower, source_is_pot=False):
    """Move tiles from source to target; returns the destination positions.
    Overflow goes to the minus tower, overflow past its 7 slots is discarded,
    and the 'one' token taken from the pot always goes to the minus tower."""
    poses = []
    remaining = list(tiles_to_move)
    for i, tile in enumerate(tiles_to_move):
        dest = minus_tower if (source_is_pot and tile.colour == "one") else target
        slot = i if isinstance(target, Pot) else len(dest.tiles)
        if slot >= len(dest.tile_coords):
            if dest.idx == 0:  # minus tower (or pot) is full: discard the rest
                for t in remaining:
                    source.tiles.remove(t)
            else:
                poses += transfer_tiles(remaining, source, minus_tower, minus_tower)
            break
        poses.append(dest.tile_coords[slot])
        source.tiles.remove(tile)
        dest.tiles.add(tile)
        tile.parent = dest
        tile.idx = slot + 1
        remaining.remove(tile)
    return poses


# ----------------------------- popups -----------------------------

class Popup:
    def __init__(self, parent, idx):
        self.parent = parent
        self.idx = idx
        self.visible = False
        self.texts = []
        self.buttons = []

    def build(self):
        unit = game_state.unit
        cut_size = int(unit * 0.03)
        self.border_radius = int(unit * 0.02)
        self.octagon_image = crop_image_to_octagon(
            game_state.popup_image, self.original_rect, cut_size, game_state.border_col, self.border_radius)
        self.rect = pygame.Rect(self.original_rect.x - self.border_radius, self.original_rect.y - self.border_radius,
                                self.original_rect.width + self.border_radius * 2,
                                self.original_rect.height + self.border_radius * 2)

    def handle_event(self, event):
        for button in list(self.buttons):
            button.handle_event(event)

    def add_text(self, message, ratio, y):
        """Centred line of text at pixel row y, shrunk to fit the popup width. Empty messages are skipped."""
        if message:
            sw, sh = game_state.screen_dimensions
            rect = self.original_rect
            self.texts.append(UIText(message, (rect.centerx / sw, y / sh), fit_ratio(message, ratio, rect.width * 0.9)))

    def draw(self, surface):
        if self.visible:
            surface.blit(self.octagon_image, (self.rect.x, self.rect.y))
            for text in self.texts:
                text.draw(surface)
            for button in self.buttons:
                button.draw(surface)


class NewRoundPopup(Popup):
    def __init__(self, parent, idx):
        super().__init__(parent, idx)
        self.build()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        parent = self.parent
        self.next_player = parent.next_round_starting_game_board or parent.board_at(1)
        self.next_player_col = game_state.player_cols[self.next_player.idx - 1]
        self.next_player_name = self.next_player.text_messages[0]
        self.round_number = parent.round_number
        self.pos = parent.popup_coords[self.idx - 1]
        self.messages = [f"Round {self.round_number}", f"{self.next_player_name} goes first"]
        self.colours = [None, self.next_player_col]
        if self.next_player_name == "You":
            self.messages[1] = "You go first"
        self.size_ratios = [0.12, 0.075]
        unit = game_state.unit
        dims = [resources.font(int(unit * self.size_ratios[i])).size(self.messages[i])
                for i in range(len(self.messages))]
        self.width = min(max([w for (w, h) in dims] + [max(sh, sw) * 0.3]) * 1.2, max(sh, sw) * 0.45)
        self.height = sum(h for (w, h) in dims) + 10
        self.original_rect = pygame.Rect(self.pos[0] - self.width // 2, self.pos[1] - self.height // 2,
                                         self.width, self.height)
        super().build()
        self.generate_texts()

    def generate_texts(self):
        (sw, sh) = game_state.screen_dimensions
        self.texts.clear()
        h = self.original_rect.height
        for i, (msg, size_ratio, colour) in enumerate(zip(self.messages, self.size_ratios, self.colours)):
            y = self.original_rect.y + h / 3.2 + i * (h / 2.3)
            x = self.original_rect.centerx
            self.texts.append(UIText(msg, (x / sw, y / sh), size_ratio, colour))


class EndGamePopup(Popup):
    """Built when the game ends (GamePage._animate_end_game) and on resize, not on creation."""

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        boards = self.parent.game_boards
        self.pos = self.parent.popup_coords[self.idx - 1]
        messages = [f"{g.text_messages[0]}: {g.text_messages[1]}" for g in boards]
        player_scores = [(msg, int(g.text_messages[1]), col)
                         for msg, g, col in zip(messages, boards, game_state.player_cols)]
        player_scores.sort(key=lambda x: x[1], reverse=True)
        self.messages = [msg for msg, _, _ in player_scores]
        self.colours = [col for _, _, col in player_scores]
        self.size_ratios = [0.075] * 4 if game_state.landscape else [0.1] * 4
        self.width = sw * 0.35 if game_state.landscape else sw * 0.8
        self.height = sh * 0.8 if game_state.landscape else sh * 0.425
        self.original_rect = pygame.Rect(self.pos[0] - self.width // 2, self.pos[1] - self.height // 2,
                                         self.width, self.height)
        super().build()
        self.generate_texts()
        self.create_buttons(sw, sh)

    def generate_texts(self):
        (sw, sh) = game_state.screen_dimensions
        h = self.original_rect.height
        n = self.parent.number_of_players
        self.texts.clear()
        players_scores = [(g.text_messages[0], g.text_messages[1]) for g in self.parent.game_boards]
        max_score = max(int(score) for _, score in players_scores)
        winners = [(name, score) for name, score in players_scores if int(score) == max_score]
        if len(winners) > 1:
            results_msg, results_msg_size = "It's a draw!", 0.1
        elif winners[0][0] == "You":
            results_msg, results_msg_size = "You Win!", 0.1
        else:
            results_msg = f"{winners[0][0]} Wins"
            font = resources.font(int(game_state.unit * 0.1))
            results_msg_size = min(0.1, 0.1 * (self.original_rect.width * 0.95) / font.size(results_msg)[0])
        self.texts.append(UIText(results_msg, (self.original_rect.centerx / sw, (self.original_rect.y + h / 9) / sh),
                                 results_msg_size))
        text_rects = []
        self.text_coords = []
        for i, (msg, size_ratio) in enumerate(zip(self.messages, self.size_ratios)):
            x = self.original_rect.centerx
            y = self.original_rect.centery + (i - n * 0.5 + 0.2) * (h / (2 * n ** 1.1))
            tw, th = resources.font(int(min(sh, sw * 0.8) * size_ratio)).size(msg)
            text_rect = pygame.Rect(0, 0, tw, th)
            text_rect.center = (x, y)
            text_rects.append(text_rect)
        furthest_right = max(rect.right for rect in text_rects) - sw * 0.01
        for rect in text_rects:
            rect.right = furthest_right
            self.text_coords.append(rect.center)
        for msg, (x, y), size_ratio, colour in zip(self.messages, self.text_coords, self.size_ratios, self.colours):
            self.texts.append(UIText(msg, (x / sw, y / sh), size_ratio, colour))

    def create_buttons(self, sw, sh):
        self.buttons.clear()
        land = game_state.landscape
        size_ratio = 0.15 if land else 0.175
        self.buttons.append(TextPlateButton("Main Menu", (0.16, 0.775) if land else (0.3, 0.425), size_ratio, callback=self.parent.leave_to_menu,
                                            plate="previous.png", text_size=0.3, line_spacing=0.9))
        self.buttons.append(TextPlateButton("Play Again", (0.34, 0.775) if land else (0.7, 0.425), size_ratio,
                                            callback=self.parent.play_again,
                                            plate="green_tile.png", text_size=0.3, line_spacing=0.9))
        for button in self.buttons:
            (show if self.visible else hide)(button)


def end_game_menu():
    game_state.scenes.pop(game_state.current_scene)
    switch_scene("menu")


# ----------------------------- game page -----------------------------

BOARD_LAYOUTS = {
    (True, 4): [((0.73, 0.25), 0.925), ((0.6, 0.6), 0.45), ((0.73, 0.825), 0.45), ((0.86, 0.6), 0.45)],
    (True, 3): [((0.73, 0.3), 0.925), ((0.595, 0.725), 0.45), ((0.855, 0.725), 0.45)],
    (True, 2): [((0.73, 0.275), 0.925), ((0.73, 0.725), 0.625)],
    (False, 4): [((0.525, 0.65), 0.875), ((0.275, 0.81), 0.4125), ((0.5125, 0.915), 0.4125), ((0.75, 0.81), 0.4125)],
    (False, 3): [((0.525, 0.65), 0.875), ((0.275, 0.84), 0.4125), ((0.75, 0.84), 0.4125)],
    (False, 2): [((0.525, 0.65), 0.875), ((0.5125, 0.85), 0.75)],
}


class GamePage(Page):
    """Shared game logic. Defaults are the multiplayer behaviour (boards rotate to position 1);
    SeatedGame (single player, online) overrides the hooks."""

    END_BLOCKS_DELAY = 0.1  # wait after the last end-game block (single player: 0)
    END_POPUP_DELAY = 1.0   # wait before the end popup (single player: 0.5)

    def __init__(self, type, player_names=None):
        self.type = type
        self.player_names = player_names if player_names is not None else game_state.player_names
        self.round_number = 0
        self.game_boards = []
        self.factories = []
        self.pot = None
        self.new_round_popup = None
        self.end_game_popup = None
        self.animating = False
        self.animation_timer = 0
        self.game_boards_rotating = False
        self.delay_before_rotating = 0
        self.scoring = False
        self.scoring_end_game = False
        self.score_immediately = False
        self.scoring_phase = 0
        self.scoring_timer = 0
        self.game_boards_scored = 0
        self.game_boards_rotated = False
        self.current_tower_idx = 1
        self.block_idx = 0
        self.blocks = []
        self.next_round_starting_game_board = None
        self.drag_tile = None
        super().__init__()
        self.start_new_round()

    # ---------------- layout ----------------

    def player_count(self):
        return game_state.single_player_number_of_players if self.type == "single_player" \
            else game_state.multiplayer_number_of_players

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        self.tile_size = int(game_state.unit * game_state.tile_size_ratio)
        self.number_of_players = self.player_count()
        self.generate_factories(sw, sh)
        self.create_buttons(sw, sh)
        self.generate_game_boards(sw, sh)
        self.generate_popups(sw, sh)
        super().build()

    def create_buttons(self, sw, sh):
        visible = self.buttons[0].visible if self.buttons else True
        land = game_state.landscape
        top_left = corner_ratio(sw, sh, land=0.12, port=0.125)
        size_ratio = 0.12 if land else 0.15
        self.menu_button = TextPlateButton("Main Menu", top_left, size_ratio, random.randint(-20, 20),
                                                lambda: switch_scene("menu"), plate="previous.png", text_size=0.28, line_spacing=0.9)
        settings_pos = (top_left[0] * 2.5, top_left[1]) if land else (1 - top_left[0], top_left[1])
        self.settings_button = UIButton(settings_pos, size_ratio, "settings_mini.png", "settings_mini_clicked.png",
                                        callback=lambda: switch_scene("settings"), visible=visible)
        self.skip_button = UIButton(self.pot_center_ratio, size_ratio * 1.3, "next_round.png", "next_round_clicked.png",
                                    callback=self.finish_scoring, visible=False, angle=0)
        self.buttons = [self.menu_button, self.settings_button, self.skip_button]

    def generate_popups(self, sw, sh):
        if game_state.landscape:
            self.popup_coords = [(0.72 * sw, 0.5 * sh), (0.25 * sw, 0.5 * sh), (0.25*sw, 0.5*sh)]
        else:
            self.popup_coords = [(0.5 * sw, 0.54 * sh), (0.5 * sw, 0.28 * sh), (0.5*sw, 0.5*sh)]

    def generate_factories(self, sw, sh):
        if game_state.landscape:
            (equal_ratio_from_left, _) = equal_top_left_ratio("top", 0.5)
            ratio_from_left = min(0.25, equal_ratio_from_left)
            ratio_from_top = 0.5 * 1.05
        else:
            ratio_from_left = 0.5
            ratio_from_top = 0.3
        self.pot_center_ratio = (ratio_from_left, ratio_from_top)
        center = (sw * ratio_from_left, sh * ratio_from_top)
        # in portrait, extra width must not make the factory ring bigger
        size_w = sw if game_state.landscape else min(sw, sh * PORTRAIT_MAX_WIDTH_RATIO)
        radius = min(sh * ratio_from_top, size_w * ratio_from_left) * game_state.tile_size_ratio * 10
        self.factory_coords = [center]
        self.num_of_factories = 2 * self.number_of_players + 1
        angle_step = 2 * math.pi / self.num_of_factories
        for i in range(self.num_of_factories):
            angle = i * angle_step - math.pi / 2
            self.factory_coords.append((ratio_from_left * sw + radius * math.cos(angle),
                                        ratio_from_top * sh + radius * math.sin(angle)))

    def generate_game_boards(self, sw, sh):
        land = game_state.landscape
        layout = BOARD_LAYOUTS.get((land, self.number_of_players), BOARD_LAYOUTS[(land, 2)])
        self.game_board_coords = []
        self.game_board_sizes = []
        for i in range(self.number_of_players):
            pos_ratio, size = layout[i]
            self.game_board_coords.append((sw * pos_ratio[0], sh * pos_ratio[1]))
            self.game_board_sizes.append(size)

    # ---------------- setup ----------------

    def board_at(self, pos):
        """The game board currently at player position pos (1-based)."""
        return next((g for g in self.game_boards if g.player_pos == pos), None)

    def draw_tile(self):
        """Take a random tile colour from the bag (refilling if empty); None if nothing is left."""
        if not self.bag_of_tiles:
            self.refill_bag_of_tiles()
        if not self.bag_of_tiles:
            return None
        colour = self.bag_of_tiles.pop(random.randrange(len(self.bag_of_tiles)))
        self.removed_tiles.append(colour)
        return colour

    def refill_bag_of_tiles(self):
        in_play = [t.colour for factory in self.factories for t in factory.tiles] + \
                  [t.colour for board in self.game_boards for t in board.tiles] + \
                  [t.colour for board in self.game_boards for tower in board.towers for t in tower.tiles]
        self.bag_of_tiles = list((Counter(self.removed_tiles) - Counter(in_play)).elements())
        self.removed_tiles = in_play

    def populate(self, new_game=False):
        if new_game:
            self.bag_of_tiles = [colour for colour in TILE_COLOURS for _ in range(20)]
            self.removed_tiles = []
            self.game_boards = [GameBoard(self, i + 1) for i in range(self.number_of_players)]
        self.new_round_popup = NewRoundPopup(self, 1)
        if new_game or self.end_game_popup is None:
            self.end_game_popup = EndGamePopup(self, 2)
        self.popups = [self.new_round_popup, self.end_game_popup]
        self.pot = Pot(self, 0)
        self.factories = [Factory(self, i + 1) for i in range(self.num_of_factories)]
        self.sprites = self.game_boards + self.factories + [self.pot]

    def start_new_round(self):
        self.round_number += 1
        hide(self.skip_button)
        self.populate(new_game=self.round_number == 1)
        self.animating = True
        self.animation_timer = 0
        show(self.new_round_popup)

    # ---------------- hooks (overridden by subclasses) ----------------

    def start_next_turn(self):
        """Called after a move while tiles remain."""

    def on_move_made(self):
        """Called when a move completes, before start_next_turn/start_scoring."""

    def can_interact(self):
        return True

    def leave_to_menu(self):
        """End popup's Main Menu button."""
        end_game_menu()

    def play_again(self):
        """End popup's Play Again button."""
        switch_scene(f"{self.type}_num_players")

    def position_for(self, board, first_idx):
        """Player position (1-based) of board when board first_idx sits at position 1 and the rest follow in order."""
        return (board.idx - first_idx) % self.number_of_players + 1

    def is_idle(self):
        """No animation, popup, scoring or moving tile is in progress."""
        if (self.animating or self.new_round_popup.visible or self.scoring or self.scoring_end_game
                or self.game_boards_rotating or self.score_immediately):
            return False
        for board in self.game_boards:
            if board.move_made or board.animating:
                return False
            if any(t.animating for t in board.tiles):
                return False
            if any(t.animating for tower in board.towers for t in tower.tiles):
                return False
        for source in self.factories + [self.pot]:
            if source.animating or any(t.animating for t in source.tiles):
                return False
        return True

    def scoring_board(self):
        return self.board_at(1)

    def on_scoring_pass_begin(self):
        """Called when per-board round scoring begins."""

    def on_game_end_detected(self):
        """Called (per qualifying board) when a full row ends the game."""

    def advance_scoring_board(self):
        """Round scoring: current board done, move on to the next one."""
        if not self.game_boards_rotated:
            self.game_boards_rotated = True
            self.start_rotating_game_boards()
        elif not self.game_boards_rotating:
            self.scoring_phase = 1
            self.scoring_timer = 0

    def advance_end_game_board(self):
        """End-game scoring: current board done, move on to the next one."""
        if not self.game_boards_rotated:
            self.game_boards_rotated = True
            self.start_rotating_game_boards()
        elif not self.game_boards_rotating:
            self.scoring_phase = 0
            self.scoring_timer = -0.5

    def begin_next_round(self):
        """Snap the boards so the round starter is at position 1, then start the round."""
        starter = self.next_round_starting_game_board
        for board in self.game_boards:
            if board.animating:
                board.animating = False
            board.player_pos = self.position_for(board, starter.idx)
            coords = self.game_board_coords[board.player_pos - 1]
            height = self.game_board_sizes[board.player_pos - 1] * self.tile_size * 92 / 14
            snap(board, coords, board.rect.width * (height / board.rect.height))
        self.start_new_round()

    # ---------------- events and drag controller ----------------

    def handle_world_event(self, event):
        if not self.can_interact() or event.scaled_pos is None:
            return
        pos = event.scaled_pos
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
            if len(self.active_finger) == 1:
                self._start_drag(pos)
        elif event.type in (pygame.MOUSEBUTTONUP, pygame.FINGERUP):
            if self.drag_tile is not None and self.active_finger == {}:
                self._finish_drag(pos)
        elif event.type in (pygame.MOUSEMOTION, pygame.FINGERMOTION):
            if self.drag_tile is not None:
                self._move_drag(pos)

    def _flying_tiles(self):
        sources = list(self.factories) + [self.pot]
        for source in sources:
            yield from (t for t in source.tiles if t.animating)
        for board in self.game_boards:
            for tower in board.towers:
                yield from (t for t in tower.tiles if t.animating)
            yield from (t for t in board.tiles if t.animating)

    def draw_overlay(self, surface):
        lead = self.drag_tile
        if lead is not None:
            for tile in [t for t in lead.parent.tiles if t.colour == lead.colour]:
                tile.draw(surface)
        for tile in self._flying_tiles():
            tile.draw(surface)

    def _drag_group(self):
        lead = self.drag_tile
        return [t for t in lead.parent.tiles if t.colour == lead.colour]

    def _drag_target(self, pos):
        """(board, tower) under the dragged tile; board is the player-1 board."""
        board = self.board_at(1)
        if not board.rect.collidepoint(pos):
            return None, None
        overlapped = [t for t in board.towers if self.drag_tile.rect.colliderect(t.rect)]
        for tower in board.towers:
            if tower.rect.collidepoint(pos) or (len(overlapped) == 1 and tower in overlapped):
                return board, tower
        return board, None

    def _start_drag(self, pos):
        # the first-player token can't be taken on its own unless nothing else is left
        others_left = any(t.colour != "one" for src in self.factories + [self.pot] for t in src.tiles)
        for source in self.factories + [self.pot]:
            if not source.visible:
                continue
            for tile in source.tiles:
                if tile.colour == "one" and others_left:
                    continue
                if tile.visible and tile.rect.collidepoint(pos):
                    if self.drag_tile is not None:
                        self._cancel_drag()
                    self.drag_tile = tile
                    for i, t in enumerate(self._drag_group()):
                        snap(t, (pos[0] - t.rect.width * 1.04 * i, pos[1]), t.rect.width)
                    return

    def _move_drag(self, pos):
        lead = self.drag_tile
        over_board, _ = self._drag_target(pos)
        new_size = over_board.tile_size if over_board else lead.parent.tile_size
        for i, tile in enumerate(self._drag_group()):
            snap(tile, (pos[0] - lead.rect.width * 1.04 * i, pos[1]), new_size)

    def _snap_group_back(self):
        source = self.drag_tile.parent
        for tile in self._drag_group():
            snap(tile, source.tile_coords[tile.idx - 1], source.tile_size)

    def _cancel_drag(self):
        self._snap_group_back()
        self.drag_tile = None

    def _finish_drag(self, pos):
        lead = self.drag_tile
        over_board, over_tower = self._drag_target(pos)
        if over_tower is not None and over_tower.can_place(lead):
            self.execute_move(lead.parent, lead.colour, over_tower, over_board)
        else:
            self._snap_group_back()
        self.drag_tile = None

    def execute_move(self, source, colour, tower, board):
        """Take all `colour` tiles from source (factory or pot) into tower of board.
        Other factory tiles go to the pot; the board's turn is flagged as made."""
        pot = self.pot
        minus_tower = board.towers[0]
        to_move = [t for t in source.tiles if t.colour == colour]
        to_pot = [t for t in source.tiles if t.colour != colour]
        in_pot = [t for t in pot.tiles if t not in to_move + to_pot]
        to_pot = in_pot + to_pot
        from_pot = source is pot
        if from_pot:
            one = [t for t in pot.tiles if t.colour == "one"]
            to_move = one + [t for t in to_move if t.colour != "one"]
            to_pot = [t for t in to_pot if t.colour != "one"]
        sizes = [tower.tile_size] * len(to_move)
        pot_sizes = [t.size for t in to_pot]
        poses = transfer_tiles(to_move, source, tower, minus_tower, from_pot)
        pot_poses = transfer_tiles(to_pot, source, pot, minus_tower)
        everything = to_move + to_pot
        to_move, sizes = to_move[:len(poses)], sizes[:len(poses)]
        to_pot, pot_sizes = to_pot[:len(pot_poses)], pot_sizes[:len(pot_poses)]
        moving = to_move + to_pot
        for tile, pos, size in zip(moving, poses + pot_poses, sizes + pot_sizes):
            move(tile, pos, size)
        for tile in everything:
            if tile not in moving:  # overflowed past the minus tower: discarded
                hide(tile)
                snap(tile, (0, 0), 0)
        board.move_made = True

    # ---------------- scoring state machine ----------------

    def start_rotating_game_boards(self):
        self.game_boards_rotating = True
        self.delay_before_rotating = 0

    def start_scoring(self):
        self.scoring = True
        self.scoring_timer = 0
        self.scoring_phase = 0

    def finish_scoring(self):
        self.score_immediately = True

    def animate_factories(self, dt):
        """Animate factories and their tiles appearing one by one."""
        self.animation_timer += dt
        if self.animating:
            if not self.pot.started:
                self.pot.start_animation()
            latest_factory = int(self.animation_timer // 0.25)
            for factory in self.factories[:latest_factory]:
                if not factory.started:
                    factory.start_animation()
            if latest_factory >= len(self.factories):
                self.animating = False
                self.animation_timer = 0
        elif self.new_round_popup.visible:
            if self.animation_timer > 1:
                hide(self.new_round_popup)

    def animate_game_boards(self, dt):
        if self.game_boards_rotating:
            self._animate_rotation(dt)
        elif self.scoring:
            self._animate_round_scoring(dt)
        elif self.scoring_end_game:
            self._animate_end_game(dt)

    def _animate_rotation(self, dt):
        self.delay_before_rotating += dt
        if self.delay_before_rotating <= 1:
            return
        first = self.board_at(1).idx % self.number_of_players + 1  # the next board to move goes to position 1
        for board in self.game_boards:
            board.player_pos = self.position_for(board, first)
            height = self.game_board_sizes[board.player_pos - 1] * self.tile_size * 92 / 14
            width = board.original_image.get_width() * (height / board.original_image.get_height())
            move(board, self.game_board_coords[board.player_pos - 1], width)
        self.game_boards_rotating = False

    def _board_with_one(self):
        return next(g for g in self.game_boards if "one" in [t.colour for t in g.towers[0].tiles])

    def _wall_slot(self, board, tower_idx, colour):
        """(tile_index 1..25, position) of the wall cell a finished tower's tile goes to."""
        row = tower_idx - 1
        tile_index = row * 5 + WALL_COL[row][colour] + 1
        return tile_index, board.tile_coords[tile_index - 1]

    @staticmethod
    def _has_full_row(board):
        return any(all(t is not None for t in row) for row in board.grid)

    def _score_round_immediately(self):
        """Skip button: score every board at once."""
        if self.next_round_starting_game_board is None:
            self.next_round_starting_game_board = self._board_with_one()
        for board in self.game_boards:
            for tower in board.towers[1:]:
                if len(tower.tiles) == tower.idx:
                    last = list(tower.tiles)[-1]
                    last.animating = False
                    tile_index, pos = self._wall_slot(board, tower.idx, last.colour)
                    snap(last, pos, last.size)
                    for tile in list(tower.tiles)[:-1]:
                        tower.tiles.remove(tile)
                    board.place_tile(last, tile_index)
                    board.score_tile(divmod(tile_index - 1, 5))
                    tower.last_tile = None
                    tower.scored = False
            minus = board.towers[0]
            for tile in list(minus.tiles):
                board.score_tile(tile.idx, minus_tower=True)
                minus.tiles.remove(tile)
            if self._has_full_row(board):
                self.scoring_end_game = True
        self.scoring = False
        self.score_immediately = False
        self.scoring_phase = 0
        self.scoring_timer = 0
        self.game_boards_scored = 0
        for board in self.game_boards:
            hide(board.texts[2])
        if self.scoring_end_game:
            self.on_game_end_detected()  # the normal path does this; without it end-game scoring starts mid-order
        else:
            self.begin_next_round()

    def _animate_round_scoring(self, dt):
        if self.score_immediately:
            self._score_round_immediately()
            return
        self.scoring_timer += dt
        phase = self.scoring_phase
        if phase == 0:  # wait between round end and scoring
            if self.scoring_timer >= 0.8:
                show(self.skip_button)
                self.next_round_starting_game_board = self._board_with_one()
                self.game_boards_scored = 0
                self.on_scoring_pass_begin()
                self.scoring_timer = 0
                self.scoring_phase = 1
        elif phase == 1:  # wait before scoring the first tower
            if self.scoring_timer >= 0.2:
                self.game_boards_scored += 1
                self.game_boards_rotated = False
                self.scoring_timer = 0
                self.scoring_phase = 2
                self.current_tower_idx = 1
        elif phase == 2:
            self._score_towers()
        elif phase == 3:
            self._score_minus_tower()
        elif phase == 4:
            self._finish_board_scoring()

    def _score_towers(self):
        board = self.scoring_board()
        score_text = board.texts[2]
        if self.current_tower_idx < len(board.towers):
            tower = board.towers[self.current_tower_idx]
            if len(tower.tiles) == tower.idx or tower.last_tile is not None:
                if self.scoring_timer >= 0.4:
                    hide(score_text)
                    first_tile_pos = tower.tile_coords[0]
                    tower.last_tile = list(tower.tiles)[-1]
                    last = tower.last_tile
                    speed = 600 * board.tile_size / self.tile_size
                    if not tower.scored:
                        tower.scored = True
                        for tile in list(tower.tiles)[:-1]:
                            if not tile.animating:
                                move(tile, first_tile_pos, tile.size, speed=speed)
                        if not last.animating:
                            _, pos = self._wall_slot(board, tower.idx, last.colour)
                            move(last, pos, last.size, speed=speed)
                    elif last.pos[0] >= first_tile_pos[0]:
                        for tile in list(tower.tiles)[:-1]:
                            hide(tile)
                            snap(tile, (0, 0), 0)
                    if not last.animating:  # tile arrives on the wall
                        tile_index, _ = self._wall_slot(board, tower.idx, last.colour)
                        for tile in list(tower.tiles)[:-1]:
                            tower.tiles.remove(tile)
                        board.place_tile(last, tile_index)
                        board.score_tile(divmod(tile_index - 1, 5))
                        tower.last_tile = None
                        tower.scored = False
            else:
                self.scoring_timer = 0
                self.current_tower_idx += 1
        elif self.current_tower_idx == len(board.towers):  # towers done, now the minus tower
            if self.scoring_timer > 0.4:
                hide(score_text)
                self.scoring_timer = 0
                self.scoring_phase = 3 if len(board.towers[0].tiles) > 0 else 4

    def _score_minus_tower(self):
        board = self.scoring_board()
        tower = board.towers[0]
        score_text = board.texts[2]
        if len(tower.tiles) > 0 or score_text.visible:
            if 0.3 <= self.scoring_timer < 0.5:
                hide(score_text)
            if len(tower.tiles) > 0 and self.scoring_timer >= 0.5:
                tile = list(tower.tiles)[0]
                board.score_tile(tile.idx, minus_tower=True)
                tower.tiles.remove(tile)
                self.scoring_timer = 0
        else:
            self.scoring_timer = 0
            self.scoring_phase = 4

    def _finish_board_scoring(self):
        if self.game_boards_scored < self.number_of_players:
            self.advance_scoring_board()
        elif self.scoring_timer > 1:
            self.scoring = False
            self.scoring_timer = 0
            self.scoring_phase = 0
            self.game_boards_scored = 0
            for board in self.game_boards:
                if self._has_full_row(board):
                    self.scoring_end_game = True
                    self.scoring_timer += 0.5
                    self.on_game_end_detected()
            if not self.scoring_end_game:
                self.begin_next_round()

    def _animate_end_game(self, dt):
        if self.skip_button.visible:
            hide(self.skip_button)
        self.scoring_timer += dt
        if self.scoring_phase == 0:  # prepare rows, columns and diagonals of the next board
            board = self.scoring_board()
            if self.scoring_timer >= 0.2:
                self.scoring_timer = 0
                self.game_boards_scored += 1
                self.game_boards_rotated = False
                self.scoring_phase = 1
                self.block_idx = 0
                grid = board.grid
                rows = [list(row) for row in grid]
                cols = [[row[i] for row in grid] for i in range(5)]
                diags = [[grid[(i - j) % 5][j] for j in range(5)] for i in range(5)]
                self.blocks = rows + cols + diags
        elif self.scoring_phase == 1:  # score each block with a glow
            board = self.scoring_board()
            score_text = board.texts[2]
            if self.block_idx < 15:
                block = self.blocks[self.block_idx]
                if all(t is not None for t in block):
                    for t, tile in enumerate(block):
                        if self.scoring_timer >= 0.05 * t:
                            tile.show_glow = True
                    if 0.05 * 4 <= self.scoring_timer < 0.9 and not score_text.visible:
                        board.tile_score = 2 if self.block_idx < 5 else 7 if self.block_idx < 10 else 10
                        board.score = max(0, board.score + board.tile_score)
                        board.text_messages[1] = str(board.score)
                        board.text_messages[2] = f"+{board.tile_score}"
                        show(score_text)
                        for text in board.texts:
                            text.update(0)
                            game_state.mark_dirty(text.rect)
                    if self.scoring_timer >= 0.9:
                        for tile in block:
                            tile.show_glow = False
                        hide(score_text)
                    if self.scoring_timer >= 1:
                        self.block_idx += 1
                        self.scoring_timer = 0
                else:
                    self.block_idx += 1
                    self.scoring_timer = 0
            elif self.scoring_timer >= self.END_BLOCKS_DELAY:
                self.scoring_phase = 2
                self.scoring_timer = 0
        elif self.scoring_phase == 2:
            if self.game_boards_scored < self.number_of_players:
                self.advance_end_game_board()
            elif self.scoring_timer > self.END_POPUP_DELAY:
                self.scoring_end_game = False
                for factory in self.factories:
                    hide(factory)
                self.end_game_popup.build()
                show(self.end_game_popup)
                for button in self.end_game_popup.buttons:
                    show(button)
                for button in self.buttons:
                    hide(button)

    def update(self, dt):
        tracking = self.scoring or self.scoring_end_game
        board = self.scoring_board() if tracking else None
        if board is not None:
            game_state.mark_dirty(board.extended_rect)
        self.animate_factories(dt)
        self.animate_game_boards(dt)
        super().update(dt)
        if board is not None:
            game_state.mark_dirty(board.extended_rect)


class SeatedGame(GamePage):
    """GamePage where the boards never rotate and seats take turns in order: current_player_idx is the
    1-based board to move (and, while scoring, the board being scored). Used by single player and online."""

    END_BLOCKS_DELAY = 0
    END_POPUP_DELAY = 0.5

    def __init__(self, type, player_names=None):
        self.current_player_idx = 1
        self.status_message = ""
        self._bar_filled = -1     # pixels of the turn bar showing; -1 = hidden
        self._bar_cache = None    # (key, bar, outline) surfaces
        super().__init__(type, player_names)

    # ---- status line (top of the screen) and the turn-timer bar track under it ----

    def build(self):
        land = game_state.landscape
        self.texts = [UIText(self.status_message or " ", (0.35, 0.04) if land else (0.5, 0.05),
                             0.05 if land else 0.045)]
        self.status_text = self.texts[0]
        super().build()
        self.align_status_text()

    def _bar_track(self):
        sw, _ = game_state.screen_dimensions
        unit = game_state.unit
        width = int(unit * 0.4)
        text = self.status_text
        return pygame.Rect(int(sw * text.pos_ratio[0] - width / 2), text.rect.bottom + max(2, int(unit * 0.006)),
                           width, max(4, int(unit * 0.018)))

    def _set_status(self, message):
        """Show message (and follow a light/dark change made in Settings, as the text is created once)."""
        text = self.status_text
        if text.colour != game_state.text_col:
            game_state.mark_dirty(text.rect.inflate(20, 10))
            text.colour = game_state.text_col
            text.build()
        if message != self.status_message:
            self.status_message = message
            game_state.mark_dirty(text.rect.inflate(20, 10))
            text.set_message(message or " ")
            game_state.mark_dirty(text.rect.inflate(20, 10))

    def _set_bar(self, fraction):
        """Fill the bar under the status text to fraction (0..1), or hide it with None."""
        track = self._bar_track()
        filled = -1 if fraction is None else int(track.width * fraction)
        if filled != self._bar_filled:
            self._bar_filled = filled
            game_state.mark_dirty(track.inflate(6, 6))

    def draw_overlay(self, surface):
        super().draw_overlay(surface)
        if self._bar_filled < 0:
            return
        track = self._bar_track()
        key = (track.size, game_state.text_col)
        if self._bar_cache is None or self._bar_cache[0] != key:
            colour = pygame.Color(game_state.text_col)
            colour.a = 150
            bar = pygame.Surface(track.size, pygame.SRCALPHA)
            outline = pygame.Surface(track.size, pygame.SRCALPHA)
            pygame.draw.rect(bar, colour, bar.get_rect(), border_radius=track.height // 2)
            pygame.draw.rect(outline, colour, outline.get_rect(), max(1, track.height // 4),
                             border_radius=track.height // 2)
            self._bar_cache = (key, bar, outline)
        _, bar, outline = self._bar_cache
        filled = min(self._bar_filled, track.width)
        if filled:  # the left side disappears first, so what remains is anchored to the right
            surface.blit(bar, (track.right - filled, track.y), pygame.Rect(track.width - filled, 0, filled, track.height))
        surface.blit(outline, track.topleft)  # full-bar outline: progress reads even when low

    def next_player(self):
        self.current_player_idx = self.current_player_idx % len(self.game_boards) + 1

    def align_status_text(self):
        """Portrait: the status text's top lines up with the top of the menu and settings buttons.
        Call after build(), once the buttons have their final rects."""
        if game_state.landscape:
            return
        text = self.status_text
        top = (self.menu_button.rect.top + self.settings_button.rect.top) / 2
        text.pos_ratio = (text.pos_ratio[0], (top + text.rect.height / 2) / game_state.screen_dimensions[1])
        text.build()

    def on_move_made(self):
        self.next_player()

    def scoring_board(self):
        return next(g for g in self.game_boards if g.idx == self.current_player_idx)

    def scored_first(self):
        """The board scored first in every scoring pass (round and end game); the rest follow in seat order."""
        return 1

    def on_scoring_pass_begin(self):
        self.current_player_idx = self.scored_first()

    def on_game_end_detected(self):
        self.current_player_idx = self.scored_first()

    def advance_scoring_board(self):
        self.scoring_phase = 1
        self.scoring_timer = 0
        self.next_player()

    def advance_end_game_board(self):
        self.scoring_phase = 0
        self.scoring_timer = 0
        self.next_player()

    def begin_next_round(self):
        self.current_player_idx = self.next_round_starting_game_board.idx
        self.start_new_round()