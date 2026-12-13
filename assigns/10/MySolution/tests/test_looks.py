"""The looks: how the pages are dressed, and the promise that a look changes
nothing else.

A look is one stylesheet in studio/looks/. The server is started with one of
them (--look) and sends it as /studio/look.css. What is shown and what is
hidden is decided by studio/base.css, which every page loads first and which
no look can overrule.

The colour checks compute the WCAG contrast ratio of the pairs of text and
background colours a look uses, straight from the stylesheet's own variables,
so a change of palette that makes text hard to read fails here.
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

from MySolution.app import DEFAULT_LOOK, LOOKS_DIR, STUDIO_DIR, available_looks, create_app

from .db_support import temp_directory, temp_store
from .process_support import ASSIGN10_DIR, get, start_site

PAGES = ("index.html", "signin.html", "register.html")
READABLE = 4.5                # WCAG 2 level AA for text of ordinary size


def stylesheet(name: str) -> str:
    """A stylesheet's rules, without its comments."""
    path = STUDIO_DIR / "base.css" if name == "base" else LOOKS_DIR / f"{name}.css"
    return re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)


def every_stylesheet() -> tuple[str, ...]:
    return ("base", *available_looks())


class LookFilesTests(unittest.TestCase):

    def test_the_looks_are_the_stylesheets_in_the_looks_folder(self):
        self.assertEqual(available_looks(), ("classic", "sage"))
        self.assertEqual(DEFAULT_LOOK, "sage")
        self.assertIn(DEFAULT_LOOK, available_looks())

    def test_every_page_loads_the_shared_rules_and_then_the_look(self):
        for name in PAGES:
            with self.subTest(page=name):
                page = (STUDIO_DIR / name).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"<link\b[^>]*>", page),
                                 ['<link rel="stylesheet" href="/studio/base.css">',
                                  '<link rel="stylesheet" href="/studio/look.css">'])

    def test_no_stylesheet_loads_anything_from_elsewhere(self):
        # The Content Security Policy would refuse it anyway, and a look that
        # counted on it would be a broken look. The one thing a stylesheet may
        # load is a font file that this site serves itself.
        for name in every_stylesheet():
            with self.subTest(stylesheet=name):
                css = stylesheet(name).lower()
                for loader in ("@import", "image-set(", "expression(", "http:", "https:", "//"):
                    self.assertNotIn(loader, css)
                for loaded in re.findall(r"url\(([^)]*)\)", css):
                    self.assertRegex(loaded, r'^"/studio/fonts/[a-z0-9-]+\.woff2"$')

    def test_every_font_a_look_names_is_served_by_this_site_with_its_licence(self):
        fonts = STUDIO_DIR / "fonts"
        named = {Path(path).name for name in every_stylesheet()
                 for path in re.findall(r'url\("([^"]+)"\)', stylesheet(name))}
        self.assertEqual(named, {path.name for path in fonts.glob("*.woff2")})      # none missing, none unused
        self.assertEqual(len(named), 6)
        for licence in ("LICENSE-roboto.txt", "LICENSE-roboto-mono.txt"):
            self.assertIn("Apache License", (fonts / licence).read_text(encoding="utf-8"))
        client = create_app(store=temp_store(self)).test_client()
        for name in sorted(named):
            with self.subTest(font=name):
                response = client.get(f"/studio/fonts/{name}")
                self.assertEqual((response.status_code, response.mimetype), (200, "font/woff2"))
                self.assertEqual(response.get_data()[:4], b"wOF2")
                response.close()

    def test_what_is_hidden_is_decided_by_the_shared_rules_alone(self):
        rules = [" ".join(rule.split()) for rule in re.findall(r"[^{}]+\{[^{}]*\}", stylesheet("base"))]
        self.assertEqual(rules, ['[hidden] { display: none !important; }',
                                 'body:not([data-mode="user"]) .account-only { display: none !important; }',
                                 'body:not([data-mode="guest"]) .guest-only { display: none !important; }'])
        for look in available_looks():
            with self.subTest(look=look):
                self.assertNotIn("!important", stylesheet(look))      # so no look can show what a page hid

    def test_every_stylesheet_is_well_formed(self):
        # One missing brace silently swallows every rule after it.
        for name in every_stylesheet():
            with self.subTest(stylesheet=name):
                depth = deepest = 0
                for character in stylesheet(name):
                    depth += (character == "{") - (character == "}")
                    deepest = max(deepest, depth)
                    self.assertGreaterEqual(depth, 0)
                self.assertEqual(depth, 0)
                self.assertLessEqual(deepest, 2)                       # a rule, or a rule inside one @media


# ------------------------------------------------------------------ colours

Colour = tuple[float, float, float, float]          # red, green, blue (0-255), and opacity (0-1)


def colour(value: str) -> Colour:
    value = value.strip()
    if match := re.fullmatch(r"#([0-9a-fA-F]{6})", value):
        number = int(match.group(1), 16)
        return (number >> 16 & 255, number >> 8 & 255, number & 255, 1.0)
    if match := re.fullmatch(r"rgb\((\d+) (\d+) (\d+) / (\d+)%\)", value):
        return (int(match[1]), int(match[2]), int(match[3]), int(match[4]) / 100)
    raise ValueError(f"not a colour this test can read: {value!r}")


def palette(look: str, block: int = 0) -> dict[str, Colour]:
    """The colours a look names in its :root block (the first one, unless told otherwise)."""
    blocks = re.findall(r":root\s*\{([^}]*)\}", stylesheet(look))
    declared = re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", blocks[block])
    return {name: colour(value) for name, value in declared if value.strip().startswith(("#", "rgb("))}


def laid_over(top: Colour, bottom: Colour) -> Colour:
    opacity = top[3]
    return (*(opacity * above + (1 - opacity) * below for above, below in zip(top[:3], bottom[:3])), 1.0)


def luminance(shade: Colour) -> float:
    def linear(channel: float) -> float:
        channel /= 255
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
    return 0.2126 * linear(shade[0]) + 0.7152 * linear(shade[1]) + 0.0722 * linear(shade[2])


def contrast(text: Colour, background: Colour) -> float:
    lighter, darker = sorted((luminance(text), luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


class ContrastTests(unittest.TestCase):

    def assertReadable(self, colours: dict[str, Colour], text: str, *layers: str) -> None:
        """`text` on `layers`: translucent washes first, the solid colour under them last."""
        background = colours[layers[-1]]
        for wash in reversed(layers[:-1]):
            background = laid_over(colours[wash], background)
        ratio = contrast(colours[text], background)
        self.assertGreaterEqual(ratio, READABLE, f"{text} on {' over '.join(layers)} is only {ratio:.2f} to 1")

    def test_the_contrast_arithmetic_matches_known_values(self):
        white, black = colour("#ffffff"), colour("#000000")
        self.assertAlmostEqual(contrast(black, white), 21.0, places=6)
        self.assertAlmostEqual(contrast(white, white), 1.0, places=6)
        self.assertAlmostEqual(contrast(white, black), contrast(black, white), places=6)
        self.assertAlmostEqual(contrast(colour("#767676"), white), 4.54, places=2)     # the usual border case
        self.assertLess(contrast(colour("#777777"), white), READABLE)
        half_black = laid_over(colour("rgb(0 0 0 / 50%)"), white)
        self.assertEqual(half_black, (127.5, 127.5, 127.5, 1.0))

    def test_every_text_colour_of_the_sage_look_is_readable_where_it_is_used(self):
        colours = palette("sage")
        for surface in ("--bg", "--rail", "--bar", "--panel", "--raised", "--field"):
            for text in ("--text", "--muted", "--faint", "--sage-text", "--pink-text", "--coral", "--sand"):
                with self.subTest(text=text, on=surface):
                    self.assertReadable(colours, text, surface)
        for text, *layers in [
                ("--text", "--sage-wash", "--bar"), ("--muted", "--sage-wash", "--bar"),      # the selected tab
                ("--sage-text", "--sage-wash", "--rail"), ("--pink-text", "--pink-wash", "--rail"),  # the records' tiles
                ("--sage-text", "--sage-wash", "--bg"),                  # a message that something worked
                ("--coral", "--coral-wash", "--bg"),                     # a message that something failed
                ("--coral", "--coral-wash", "--panel"), ("--coral", "--coral-wash", "--raised"),  # an error inside a form
                ("--sand", "--sand-wash", "--panel"),                    # the notice of a conflict
                ("--pink-text", "--pink-wash", "--panel"),               # Unsaved changes
                ("--pink-text", "--pink-wash", "--bar"),                 # the account's initial
                ("--text", "--sage-wash", "--field"),                    # the guest's way in, under the pointer
                ("--sage-ink", "--sage"), ("--sage-ink", "--sage-deep"),  # the main button, and under the pointer
                ("--pink-ink", "--pink"), ("--pink-ink", "--pink-deep"),  # the Run button, and under the pointer
                # The two dark places: the status strip, and the hero from its lightest corner to its darkest.
                ("--sage", "--dark"), ("--on-dark-muted", "--dark"), ("--on-dark-coral", "--dark"),
                ("--on-dark", "--dark-top"), ("--on-dark", "--dark"),
                ("--on-dark-muted", "--dark-top"), ("--pink", "--dark-top"), ("--pink", "--dark"),
                ("--sage-ink", "--sage")]:
            with self.subTest(text=text, on=layers):
                self.assertReadable(colours, text, *layers)

    def test_every_text_colour_of_the_classic_look_is_readable_in_light_and_in_dark(self):
        for block, scheme in ((0, "light"), (1, "dark")):
            colours = palette("classic", block)
            for text, background in [("--text", "--bg"), ("--text", "--panel"), ("--text", "--code-bg"),
                                     ("--muted", "--bg"), ("--muted", "--panel"), ("--muted", "--code-bg"),
                                     ("--ok", "--code-bg"), ("--bad", "--code-bg"),      # the status line
                                     ("--accent", "--bg"), ("--accent", "--panel"), ("--accent-text", "--accent"),
                                     ("--ok", "--ok-bg"), ("--ok", "--panel"),
                                     ("--bad", "--bad-bg"), ("--bad", "--panel"), ("--bad", "--bg"),
                                     ("--warn", "--warn-bg")]:
                with self.subTest(scheme=scheme, text=text, on=background):
                    self.assertReadable(colours, text, background)

    def test_a_pair_that_is_hard_to_read_is_reported(self):
        colours = palette("sage")
        with self.assertRaisesRegex(AssertionError, r"--line on --bg is only 1\.\d\d to 1"):
            self.assertReadable(colours, "--line", "--bg")              # a border colour, never used for text


# ------------------------------------------------------------- the server

class LookRouteTests(unittest.TestCase):

    def fetch(self, client, path: str) -> tuple[int, str, bytes, str]:
        response = client.get(path)
        answer = (response.status_code, response.mimetype, response.get_data(), response.headers.get("Cache-Control", ""))
        response.close()
        return answer

    def test_the_app_sends_the_look_it_was_built_with(self):
        sent = {}
        for look in available_looks():
            with self.subTest(look=look):
                client = create_app(store=temp_store(self), look=look).test_client()
                status, mimetype, body, caching = self.fetch(client, "/studio/look.css")
                self.assertEqual((status, mimetype), (200, "text/css"))
                self.assertEqual(body, (LOOKS_DIR / f"{look}.css").read_bytes())
                self.assertIn("max-age=0", caching)                     # a restart with another look shows at once
                sent[look] = body
        self.assertEqual(len(set(sent.values())), len(available_looks()))   # each look is its own stylesheet

    def test_without_a_choice_the_app_sends_the_default_look(self):
        client = create_app(store=temp_store(self)).test_client()
        self.assertEqual(self.fetch(client, "/studio/look.css")[2], (LOOKS_DIR / f"{DEFAULT_LOOK}.css").read_bytes())

    def test_a_look_changes_the_stylesheet_and_nothing_else(self):
        paths = ("/", "/workspace", "/register", "/studio/base.css", "/studio/js/main.js", "/studio/js/pages.js")
        answers = []
        for look in available_looks():
            client = create_app(store=temp_store(self), look=look).test_client()
            answers.append([self.fetch(client, path) for path in paths])
        for path, first, second in zip(paths, *answers):
            with self.subTest(path=path):
                self.assertEqual(first[0], 200)
                self.assertEqual(first, second)

    def test_every_look_and_the_shared_rules_can_be_fetched_by_name(self):
        client = create_app(store=temp_store(self)).test_client()
        for path in ("/studio/base.css", *(f"/studio/looks/{look}.css" for look in available_looks())):
            with self.subTest(path=path):
                self.assertEqual(self.fetch(client, path)[:2], (200, "text/css"))

    def test_an_unknown_look_is_refused_when_the_app_is_built(self):
        for look in ("plain", "", "SAGE", "sage.css", "../base", "looks/sage", "sage/../classic"):
            with self.subTest(look=look):
                with self.assertRaisesRegex(ValueError, "the looks are: classic, sage"):
                    create_app(store=temp_store(self), look=look)


class LookCommandLineTests(unittest.TestCase):

    def test_an_unknown_look_does_not_start(self):
        database = temp_directory(self) / "studio.sqlite3"
        result = subprocess.run([sys.executable, "-B", "-m", "MySolution", "--port", "0", "--db", str(database),
                                 "--look", "plain"], cwd=ASSIGN10_DIR, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice: 'plain'", result.stderr)
        self.assertIn("classic", result.stderr)
        self.assertIn("sage", result.stderr)
        self.assertNotIn("Running on", result.stderr + result.stdout)
        self.assertFalse(database.exists())                             # refused before anything was touched

    def test_the_server_sends_the_look_it_was_started_with(self):
        self.assertNotEqual(DEFAULT_LOOK, "classic")                   # so the option, not the default, is what is tested
        site = start_site(temp_directory(self) / "studio.sqlite3", "--look", "classic")
        try:
            status, body, content_type = get(f"{site.url}/studio/look.css")
            self.assertEqual(status, 200)
            self.assertTrue(content_type.startswith("text/css"))
            self.assertEqual(body, (LOOKS_DIR / "classic.css").read_bytes())
        finally:
            output = site.stop()
        self.assertIn("Look: classic", output)


if __name__ == "__main__":
    unittest.main()
