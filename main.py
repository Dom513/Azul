"""main.py - AzuGo entry point (Buildozer): registers scenes and runs the main loop.

Public API: none (run as a script). Uses from globals3:
  FPS, IS_DESKTOP_WINDOWS, game_state, register_scene, switch_scene, handle_resize, log_once

Scenes registered (module -> class, name, mode):
  menu3.Menu "menu" always | settings3.Settings "settings" once | donate3.Support "support" always
  howtoplay3.HowToPlay "how_to_play" always | single_player3.SinglePlayer "single_player" once
  multiplayer3.register_multiplayer_scenes() adds "multiplayer" (once), "multiplayer_mode", "online_menu",
  "online_join", "online_lobby", "online_game" (once)

Rendering: only the union of this frame's dirty rects is redrawn (background sub-rect, then the
scene clipped to it); frames with no dirty rects skip display.flip().
"""

import logging
import traceback

import pygame

pygame.init()  # must run before globals3 is imported (it opens the display)

from globals3 import (FPS, IS_DESKTOP_WINDOWS, game_state, handle_resize, log_once,  # noqa: E402
                      register_scene, switch_scene)

ALWAYS_FLIP = False  # set True if the screen ever blanks after the app is resumed on Android

from donate3 import Support  # noqa: E402
from howtoplay3 import HowToPlay  # noqa: E402
from menu3 import Menu  # noqa: E402
from multiplayer3 import register_multiplayer_scenes  # noqa: E402
from online3 import session  # noqa: E402
from settings3 import Settings  # noqa: E402
from single_player3 import SinglePlayer  # noqa: E402

# (scene name, factory, mode): "always" = recreated every visit, "once" = created once and kept
SCENES = [
    ("menu", Menu, "always"),
    ("settings", Settings, "once"),
    ("support", Support, "always"),
    ("how_to_play", HowToPlay, "always"),
    ("single_player", SinglePlayer, "once"),
]

# events that mean "the window contents may have been lost" (names differ by pygame version)
REDRAW_EVENTS = tuple(getattr(pygame, name) for name in
                      ("WINDOWEXPOSED", "WINDOWRESTORED", "WINDOWSHOWN",
                       "WINDOWFOCUSGAINED", "APP_DIDENTERFOREGROUND") if hasattr(pygame, name))

BACK_KEYS = (pygame.K_AC_BACK, pygame.K_ESCAPE)
FOREGROUND_EVENT = getattr(pygame, "APP_DIDENTERFOREGROUND", None)  # app resumed: the room stream may be dead


def register_scenes():
    for name, factory, mode in SCENES:
        register_scene(name, factory, mode)
    register_multiplayer_scenes()


def report_error(stage):
    """Log each distinct error once instead of crashing or hiding it."""
    key = traceback.format_exc()
    log_once(f"{stage} error:\n{key}")


def draw_scene(scene):
    """Redraw the dirty area; returns True if anything was drawn."""
    rects = game_state.rects_to_draw
    if not rects:
        return False
    screen = game_state.fullscreen
    area = rects[0].unionall(rects[1:]).clip(screen.get_rect())
    if area.width <= 0 or area.height <= 0:
        return False
    try:
        screen.blit(game_state.bg_image, area.topleft, area)
        if screen.get_size() == tuple(game_state.screen_dimensions):
            scene.draw(screen, area)  # draw straight onto the display, clipped to the dirty area
        else:  # display size differs from the logical size: draw offscreen and scale
            offscreen = scene.screen
            scene.draw(offscreen, None, clear=True)
            screen.blit(pygame.transform.scale(offscreen, screen.get_size()), area.topleft, area)
    except Exception:  # noqa: BLE001 - keep the app alive, log once per distinct error
        screen.set_clip(None)
        report_error("draw")
    return True


def main_loop():
    clock = pygame.time.Clock()
    register_scenes()
    switch_scene("menu")
    if game_state.current_scene not in game_state.scenes:
        logging.getLogger("azugo").error("no 'menu' scene registered - nothing to run")
        pygame.quit()
        return

    while game_state.running:
        dt = clock.tick(FPS) / 1000
        session.touch_app()  # being in the app counts as online (online/ entry, players-online count)

        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN and event.key in BACK_KEYS:
                # Any scene can define on_back() to handle the Android back key / ESC itself.
                # Settings returns to the scene it came from; OnlineLobby cancels the search;
                # OnlineGame opens the leave confirm popup (or acts as Stay / Main menu if one is
                # already open). Scenes without on_back() go to the menu.
                back_scene = game_state.scenes.get(game_state.current_scene)
                if back_scene is not None and hasattr(back_scene, "on_back"):
                    back_scene.on_back()
                else:
                    switch_scene("menu")
            elif event.type == pygame.QUIT:
                game_state.running = False
            elif event.type == pygame.VIDEORESIZE and IS_DESKTOP_WINDOWS:
                handle_resize(event.w, event.h)
            elif event.type in REDRAW_EVENTS:
                if event.type == FOREGROUND_EVENT:
                    session.reconnect_stream()
                game_state.mark_dirty()
            else:
                scene = game_state.scenes.get(game_state.current_scene)
                if scene is not None:
                    try:
                        scene.handle_event(event)
                    except Exception:  # noqa: BLE001 - one bad event must not kill the app
                        report_error("event")

        scene = game_state.scenes[game_state.current_scene]
        try:
            scene.update(dt)
        except Exception:  # noqa: BLE001
            report_error("update")

        # Redraw fix: a scene switch triggered from inside update() (e.g. the lobby
        # starting the game) leaves this frame about to draw the OLD scene while
        # switch_scene has already moved current_scene on. Re-read the current scene;
        # if it changed, mark the whole screen dirty and draw the NEW scene this frame
        # so nothing from the old scene shows through (the half-and-half glitch).
        # Side effect: this also covers any other scene switch fired from update().
        new_scene = game_state.scenes[game_state.current_scene]
        if new_scene is not scene:
            game_state.mark_dirty()
            scene = new_scene

        drew = draw_scene(scene)
        game_state.rects_to_draw = []
        if drew or ALWAYS_FLIP:
            pygame.display.flip()

    session.shutdown()  # stop the online worker thread
    pygame.quit()


if __name__ == "__main__":
    pygame.display.set_caption("Azul")
    main_loop()