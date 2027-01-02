#!/usr/bin/env python3
"""Dependency-free regression tests for the bundled scripts.

Run from the repo root:
    python3 -m unittest discover -s tests -v

Uses only the standard library (unittest). Pure-function behaviour is tested by
importing the scripts directly; CLI/exit-code behaviour (validate, importers) is
tested via subprocess against tiny temp fixtures. No Graphviz/draw.io needed —
auto-layout is exercised through to_drawio() with synthetic node positions.
"""

import base64
import gzip
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
import urllib.parse
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "drawio-skill", "scripts")
DATA = os.path.join(ROOT, "skills", "drawio-skill", "data")


def load(name):
    """Import a bundled script module by file path."""
    path = os.path.join(SCRIPTS, name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(script, *args, **kw):
    """Run a script as a subprocess; return CompletedProcess."""
    env = kw.pop("env", os.environ.copy()).copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS, script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        **kw,
    )


class TestShapeSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("shapesearch")
        with gzip.open(
            os.path.join(DATA, "shape-index.json.gz"), "rt", encoding="utf-8"
        ) as f:
            cls.shapes = json.load(f)
        cls.tm = cls.m.build_tag_map(cls.shapes)

    def search(self, q, n=5):
        return self.m.search(self.shapes, self.tm, q, n)

    def test_soundex(self):
        self.assertEqual(self.m.soundex("Robert"), "R163")
        self.assertEqual(self.m.soundex("Jackson"), "J250")

    def test_index_loaded(self):
        self.assertGreater(len(self.shapes), 10000)
        self.assertTrue(self.tm)

    def test_known_shapes(self):
        self.assertIn("Lambda", self.search("aws lambda")[0]["title"])
        self.assertIn("Actor", self.search("uml actor")[0]["title"])

    def test_title_exact_ranking(self):
        # The v1.11.1 fix: the shape literally titled "DynamoDB" ranks first,
        # above tag-only neighbours like "Attribute".
        self.assertEqual(self.search("aws dynamodb")[0]["title"], "DynamoDB")

    def test_no_match_is_empty(self):
        self.assertEqual(self.search("zzzznotashape"), [])


class TestAiIcons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("aiicons")
        with open(os.path.join(DATA, "lobe-icons.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        cls.fam = cls.m.families(manifest["icons"])

    def test_families_group_variants(self):
        self.assertIn("claude", self.fam)
        self.assertIn("claude-color", self.fam["claude"])
        self.assertIn("googlecloud-brand", self.fam["googlecloud"])
        self.assertIn("alibabacloud-text-cn", self.fam["alibabacloud"])
        self.assertNotIn("googlecloud-brand", self.fam)
        self.assertNotIn("alibabacloud-text-cn", self.fam)

    def test_search_matches_brand(self):
        self.assertEqual(self.m.search(self.fam, "claude", 1)[0], "claude")
        # token matching: a brand word inside a phrase still matches
        self.assertEqual(self.m.search(self.fam, "use the openai logo", 1)[0], "openai")
        self.assertEqual(self.m.search(self.fam, "Atlas Cloud", 1)[0], "atlascloud")

    def test_search_does_not_return_variant_brands(self):
        matches = self.m.search(self.fam, "google cloud", 8)
        self.assertIn("googlecloud", matches)
        self.assertNotIn("googlecloud-brand", matches)
        matches = self.m.search(self.fam, "alibaba cloud", 8)
        self.assertIn("alibabacloud", matches)
        self.assertNotIn("alibabacloud-text-cn", matches)

    def test_variant_preference(self):
        # claude has a colour variant; openai is mono-only -> falls back.
        self.assertEqual(
            self.m.pick_variant("claude", self.fam["claude"], "color"), "claude-color"
        )
        self.assertEqual(
            self.m.pick_variant("openai", self.fam["openai"], "color"), "openai"
        )
        self.assertEqual(
            self.m.pick_variant("googlecloud", self.fam["googlecloud"], "text"),
            "googlecloud-brand",
        )

    def test_remote_host_allowlist(self):
        self.assertEqual("https://unpkg.com/x", self.m.safe_url("https://unpkg.com/x"))
        with self.assertRaises(ValueError):
            self.m.safe_url("https://attacker.invalid/icon.svg")

    def test_unknown_brand(self):
        self.assertEqual(self.m.search(self.fam, "definitelynotabrand", 3), [])


class TestEncodeUrl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("encode_drawio_url")

    @staticmethod
    def decode(b64):
        # Reverse the encoder: inflate, then decodeURIComponent.
        inflated = zlib.decompress(base64.b64decode(b64), -zlib.MAX_WBITS).decode(
            "utf-8"
        )
        return urllib.parse.unquote(inflated)

    def test_roundtrip_cjk_and_percent(self):
        # The v1.11.0 fix: encodeURIComponent before deflate keeps % and CJK safe.
        xml = '<mxGraphModel><root><mxCell value="登录 100% &amp; ok"/></root></mxGraphModel>'
        b64 = self.m._deflate_b64(xml)
        self.assertEqual(self.decode(b64), xml)

    def test_viewer_and_editor_urls(self):
        xml = "<mxGraphModel><root/></mxGraphModel>"
        self.assertIn("viewer.diagrams.net", self.m.encode(xml))
        self.assertIn("#R", self.m.encode(xml))
        self.assertIn("app.diagrams.net", self.m.edit_url(xml))
        self.assertIn("#create=", self.m.edit_url(xml))


class TestAutolayoutColor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("autolayout")
        cls.pal = cls.m.load_palette()

    def test_palette_from_design_file(self):
        # Sourced from styles/built-in/default.json, not the inline fallback.
        self.assertNotEqual(self.pal, self.m._FALLBACK_PALETTE)
        self.assertEqual(self.pal[0], ("#dae8fc", "#6c8ebf"))  # primary

    def _render(self, color):
        graph = {
            "direction": "TB",
            "nodes": [
                {"id": "a", "label": "A", "group": "mod1"},
                {"id": "b", "label": "B", "group": "mod2"},
                {"id": "c", "label": "C", "style": "fillColor=#ff0000;"},
                {"id": "d", "label": "D"},
            ],
            "edges": [],
        }
        pos = {"a": (1, 4), "b": (3, 4), "c": (5, 4), "d": (7, 4)}
        return self.m.to_drawio(graph, 5, pos, {}, color=color)

    def test_grouped_nodes_coloured(self):
        out = self._render(color=True)
        self.assertIn("fillColor=#d5e8d4", out)  # b tinted by mod2 (success/green)
        self.assertIn("strokeColor=#82b366", out)  # mod2 container border colour
        self.assertIn("fillColor=#ff0000", out)  # explicit style preserved

    def test_mono_disables_colour(self):
        out = self._render(color=False)
        self.assertIn("strokeColor=#999999", out)  # grey container
        self.assertNotIn("fillColor=#d5e8d4", out)  # no group tint
        self.assertIn("fillColor=#ff0000", out)  # explicit style still wins

    def test_graph_level_spacing(self):
        # Importers emitting icon nodes ask for extra separation (labels render
        # below the shape); the keys pass straight through to dot.
        dot = self.m.build_dot(
            {"nodes": [{"id": "a"}], "edges": [], "ranksep": 0.7, "nodesep": 0.6}
        )
        self.assertIn("ranksep=0.70;", dot)
        self.assertIn("nodesep=0.60;", dot)

    def test_node_link_wraps_userobject(self):
        out = self.m.to_drawio(
            {
                "direction": "TB",
                "nodes": [{"id": "n", "label": "L", "link": "data:page/id,p2"}],
                "edges": [],
            },
            5,
            {"n": (1, 1)},
            {},
            color=True,
        )
        self.assertIn('<UserObject label="L" link="data:page/id,p2" id="n">', out)
        self.assertNotIn('value="L"', out)  # label moved to the wrapper

    def test_edge_style_passthrough(self):
        out = self.m.to_drawio(
            {
                "direction": "TB",
                "nodes": [{"id": "a"}, {"id": "b"}],
                "edges": [{"source": "a", "target": "b", "style": "endArrow=ERone;"}],
            },
            5,
            {"a": (1, 1), "b": (3, 1)},
            {},
            color=True,
        )
        self.assertIn("endArrow=ERone;", out)

    def test_label_newline_becomes_entity(self):
        out = self.m.to_drawio(
            {
                "direction": "TB",
                "nodes": [{"id": "n", "label": "one\ntwo"}],
                "edges": [],
            },
            5,
            {"n": (1, 1)},
            {},
            color=True,
        )
        self.assertIn("one&#xa;two", out)

    def test_escapes_special_chars(self):
        # Ids/edges with a quote or backslash must be escaped in the DOT input
        # (else they corrupt the Graphviz source); a style with a quote must be
        # XML-escaped in the emitted mxCell.
        dot = self.m.build_dot(
            {
                "nodes": [{"id": 'a"x'}, {"id": "b\\y"}],
                "edges": [{"source": 'a"x', "target": "b\\y"}],
            }
        )
        self.assertIn(r'"a\"x"', dot)
        self.assertIn(r'"b\\y"', dot)
        out = self.m.to_drawio(
            {
                "direction": "TB",
                "nodes": [{"id": "n", "label": "L", "style": 'fillColor="#fff";'}],
                "edges": [],
            },
            5,
            {"n": (1, 1)},
            {},
            color=True,
        )
        self.assertIn("&quot;", out)


class TestDiagramIr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = load("diagram_ir")

    def test_grid_fallback_keeps_drill_down_links(self):
        """Without Graphviz, write_drawio lays out a grid; links must survive it."""
        d = self.d
        real = d._load_autolayout()
        ir = d.normalize_ir(
            {
                "schema": d.SCHEMA,
                "nodes": [
                    {"id": "api", "label": "API"},
                    {"id": "db", "label": "DB"},
                ],
                "edges": [{"source": "api", "target": "db"}],
            }
        )
        ids = [n["id"] for n in ir["nodes"]]
        views = [
            {"name": "A", "id": "a", "nodes": ids},
            {"name": "B", "id": "b", "nodes": ids},
        ]

        class NoGraphviz:
            @staticmethod
            def build_dot(graph):
                return real.build_dot(graph)

            @staticmethod
            def wrap_page(cells, page_id=None, name=None):
                return real.wrap_page(cells, page_id=page_id, name=name)

            @staticmethod
            def layout(_dot):
                raise SystemExit("graphviz missing")

        original = d._load_autolayout
        d._load_autolayout = lambda: NoGraphviz
        try:
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, "fallback.drawio")
                d.write_drawio(ir, path, views=views)
                with open(path, encoding="utf-8") as fh:
                    xml = fh.read()
        finally:
            d._load_autolayout = original

        self.assertIn('<UserObject id="a--api" label="API"', xml)
        self.assertIn('link="data:page/id,b"', xml)
        self.assertIn('link="data:page/id,a"', xml)


class TestBuiltinPresets(unittest.TestCase):
    STYLES = os.path.join(ROOT, "skills", "drawio-skill", "styles", "built-in")

    def test_presets_conform(self):
        import glob
        import re

        hexpat = re.compile(r"^#[0-9A-Fa-f]{6}$")
        files = sorted(glob.glob(os.path.join(self.STYLES, "*.json")))
        names = {os.path.basename(f)[:-5] for f in files}
        self.assertLessEqual(
            {"default", "corporate", "handdrawn", "colorblind-safe", "dark"}, names
        )
        for f in files:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            self.assertEqual(d["name"], os.path.basename(f)[:-5])
            self.assertFalse(d.get("default"), f)  # built-ins never default
            for slot in (
                "primary",
                "success",
                "warning",
                "accent",
                "danger",
                "neutral",
                "secondary",
            ):
                pair = d["palette"][slot]
                if pair is not None:
                    self.assertRegex(pair["fillColor"], hexpat)
                    self.assertRegex(pair["strokeColor"], hexpat)
            for key in ("background", "fontColor", "edgeColor"):
                if key in d.get("extras", {}):
                    self.assertRegex(d["extras"][key], hexpat)


class TestValidateCli(unittest.TestCase):
    GOOD = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="2" value="A" vertex="1" parent="1">'
        '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="3" value="B" vertex="1" parent="1">'
        '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="4" edge="1" parent="1" source="2" target="3">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )
    BAD = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="2" value="A" vertex="1" parent="1">'
        '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="4" edge="1" parent="1" source="2" target="nope">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )
    # Edge label: a relative-positioned vertex that legitimately omits width/height.
    EDGE_LABEL = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="2" value="A" vertex="1" parent="1">'
        '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="3" value="B" vertex="1" parent="1">'
        '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="4" edge="1" parent="1" source="2" target="3">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
        '<mxCell id="5" value="lbl" style="edgeLabel;html=1;" vertex="1" '
        'connectable="0" parent="1">'
        '<mxGeometry x="0.5" y="0" relative="1" as="geometry">'
        '<mxPoint as="offset"/></mxGeometry></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def _check(self, xml):
        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(xml)
            path = f.name
        try:
            return run("validate.py", path)
        finally:
            os.unlink(path)

    def test_good_passes(self):
        self.assertEqual(self._check(self.GOOD).returncode, 0)

    def test_dangling_edge_fails(self):
        r = self._check(self.BAD)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error", r.stdout)

    def test_findings_carry_code_and_fix(self):
        # Structured-diagnostic format: stable [CODE] + a (fix: ...) hint an
        # agent can act on mechanically.
        r = self._check(self.BAD)
        self.assertIn("error: [E-DANGLING-END]", r.stdout)
        self.assertIn("(fix:", r.stdout)

    def test_json_output(self):
        import json as _json

        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(self.BAD)
            path = f.name
        try:
            r = run("validate.py", path, "--json")
        finally:
            os.unlink(path)
        self.assertEqual(r.returncode, 1)
        out = _json.loads(r.stdout)
        self.assertEqual(out["errors"], 1)
        finding = out["findings"][0]
        self.assertEqual(finding["code"], "E-DANGLING-END")
        self.assertEqual(finding["severity"], "error")
        self.assertIn("fix", finding)

    # A vertex wrapped in UserObject (link) — the edge references the wrapper id.
    LINKED = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<UserObject label="A" link="data:page/id,p2" id="2">'
        '<mxCell vertex="1" parent="1">'
        '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
        "</UserObject>"
        '<mxCell id="3" value="B" vertex="1" parent="1">'
        '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="4" edge="1" parent="1" source="2" target="3">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def test_userobject_wrapper_resolves(self):
        # The wrapper id must satisfy edge source refs (no dangling-edge error).
        r = self._check(self.LINKED)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("0 error(s)", r.stdout)

    def test_edge_label_passes(self):
        # edgeLabel vertices have no width/height; they must not be flagged
        # as missing/invalid geometry (issue #35).
        r = self._check(self.EDGE_LABEL)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("error:", r.stdout)


class TestValidateGeometry(unittest.TestCase):
    """Edge routing geometry checks (waypointed edges only)."""

    @classmethod
    def setUpClass(cls):
        cls.m = load("validate")

    @staticmethod
    def _ids(xml):
        import xml.etree.ElementTree as ET

        root = ET.fromstring(xml)
        return {c.get("id"): c for c in root.iter("mxCell")}

    # --- pure-function unit tests ---
    def test_segments_cross(self):
        c = self.m.segments_cross
        self.assertTrue(c((0, 0), (10, 10), (0, 10), (10, 0)))  # an X
        self.assertFalse(c((0, 0), (10, 0), (0, 5), (10, 5)))  # parallel
        self.assertFalse(c((0, 0), (10, 0), (10, 0), (10, 10)))  # touch at endpoint

    def test_route_hits_rect(self):
        h = self.m.route_hits_rect
        self.assertTrue(h([(0, 50), (100, 50)], (40, 40, 20, 20)))  # cuts through
        self.assertFalse(h([(0, 0), (100, 0)], (40, 40, 20, 20)))  # clear of box

    def test_abs_rect_resolves_container_offset(self):
        ids = self._ids(
            "<root>"
            '<mxCell id="c" vertex="1" parent="1">'
            '<mxGeometry x="100" y="100" width="200" height="200" as="geometry"/></mxCell>'
            '<mxCell id="ch" vertex="1" parent="c">'
            '<mxGeometry x="10" y="10" width="40" height="40" as="geometry"/></mxCell>'
            "</root>"
        )
        self.assertEqual(self.m.abs_rect(ids["ch"], ids), (110, 110, 40, 40))

    def test_endpoint_honours_exit_point(self):
        ids = self._ids(
            "<root>"
            '<mxCell id="s" vertex="1" parent="1">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="e" edge="1" parent="1" source="s" target="s" '
            'style="exitX=1;exitY=0.5;"><mxGeometry relative="1" as="geometry"/></mxCell>'
            "</root>"
        )
        self.assertEqual(self.m.endpoint(ids["e"], "source", ids), (80, 20))

    # --- CLI integration tests ---
    def _check(self, xml):
        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(xml)
            path = f.name
        try:
            return run("validate.py", path)
        finally:
            os.unlink(path)

    # Two waypointed edges forming an X that crosses at (300,300).
    CROSS = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="n1" vertex="1" parent="1"><mxGeometry x="80" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="n2" vertex="1" parent="1"><mxGeometry x="80" y="480" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="n3" vertex="1" parent="1"><mxGeometry x="480" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="n4" vertex="1" parent="1"><mxGeometry x="480" y="480" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="e1" edge="1" parent="1" source="n1" target="n4"><mxGeometry relative="1" as="geometry">'
        '<Array as="points"><mxPoint x="200" y="200"/></Array></mxGeometry></mxCell>'
        '<mxCell id="e2" edge="1" parent="1" source="n2" target="n3"><mxGeometry relative="1" as="geometry">'
        '<Array as="points"><mxPoint x="200" y="400"/></Array></mxGeometry></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    # A waypointed edge whose route passes straight through obstacle vertex 'v'.
    THROUGH = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="n1" vertex="1" parent="1"><mxGeometry x="80" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="n2" vertex="1" parent="1"><mxGeometry x="480" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="v" vertex="1" parent="1"><mxGeometry x="280" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="e" edge="1" parent="1" source="n1" target="n2"><mxGeometry relative="1" as="geometry">'
        '<Array as="points"><mxPoint x="300" y="100"/></Array></mxGeometry></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    # Same geometry as THROUGH but the edge has NO waypoints — auto-routed, so
    # its path is unknown and must NOT be geometry-checked (no false positive).
    AUTOROUTE = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="n1" vertex="1" parent="1"><mxGeometry x="80" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="n2" vertex="1" parent="1"><mxGeometry x="480" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="v" vertex="1" parent="1"><mxGeometry x="280" y="80" width="40" height="40" as="geometry"/></mxCell>'
        '<mxCell id="e" edge="1" parent="1" source="n1" target="n2">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def test_edge_crossing_warns(self):
        r = self._check(self.CROSS)
        self.assertIn("edges 'e1' and 'e2' cross", r.stdout)
        self.assertEqual(r.returncode, 0)  # warning, not error

    def test_edge_crossing_strict_fails(self):
        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(self.CROSS)
            path = f.name
        try:
            self.assertEqual(run("validate.py", path, "--strict").returncode, 1)
        finally:
            os.unlink(path)

    def test_edge_through_vertex_warns(self):
        r = self._check(self.THROUGH)
        self.assertIn("edge 'e' routes through vertex 'v'", r.stdout)

    def test_autorouted_edge_not_checked(self):
        # No waypoints -> path unknown -> no geometry warning (FP-free).
        r = self._check(self.AUTOROUTE)
        self.assertNotIn("routes through", r.stdout)
        self.assertEqual(r.returncode, 0)


class TestValidateSwimlaneWaypoints(unittest.TestCase):
    """Waypoints of container-parented edges are parent-relative, not absolute.

    draw.io renders an edge waypoint at waypoint+parent-origin, so a
    swimlane-parented edge whose points are used as absolute page coordinates
    produces phantom W-EDGE-THROUGH-VERTEX / W-EDGE-CROSS warnings (and misses
    real ones). Geometry below is in S-local coords: S at (100,100),
    A(20,60) B(20,260) C(20,160), all 120x40.
    """

    @classmethod
    def setUpClass(cls):
        cls.m = load("validate")

    @staticmethod
    def _ids(xml):
        import xml.etree.ElementTree as ET

        root = ET.fromstring(xml)
        return {c.get("id"): c for c in root.iter("mxCell")}

    SWIM = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="S" value="S" style="swimlane;" vertex="1" parent="1">'
        '<mxGeometry x="100" y="100" width="300" height="400" as="geometry"/></mxCell>'
        '<mxCell id="A" value="A" vertex="1" parent="S"><mxGeometry x="20" y="60" width="120" height="40" as="geometry"/></mxCell>'
        '<mxCell id="C" value="C" vertex="1" parent="S"><mxGeometry x="20" y="160" width="120" height="40" as="geometry"/></mxCell>'
        '<mxCell id="B" value="B" vertex="1" parent="S"><mxGeometry x="20" y="260" width="120" height="40" as="geometry"/></mxCell>'
        # e1 hugs S's right side (S-local x=200 -> abs 300): clear of C.
        '<mxCell id="e1" value="around" edge="1" parent="S" source="A" target="B">'
        '<mxGeometry relative="1" as="geometry"><Array as="points">'
        '<mxPoint x="200" y="80"/><mxPoint x="200" y="280"/></Array></mxGeometry></mxCell>'
        # e2 runs down the middle (S-local x=80 -> abs 180 = mid-C): hits C.
        '<mxCell id="e2" value="through" edge="1" parent="S" source="A" target="B">'
        '<mxGeometry relative="1" as="geometry"><Array as="points">'
        '<mxPoint x="80" y="80"/><mxPoint x="80" y="280"/></Array></mxGeometry></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def _check(self, xml):
        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(xml)
            path = f.name
        try:
            return run("validate.py", path)
        finally:
            os.unlink(path)

    def test_edge_route_shifts_waypoints_by_parent_origin(self):
        # (200,80)/(200,280) are S-relative; abs = +S origin (100,100).
        ids = self._ids(self.SWIM)
        route = self.m.edge_route(ids["e1"], ids)
        self.assertIn((300.0, 180.0), route)
        self.assertIn((300.0, 380.0), route)

    def test_origin_zero_for_layer_parented_edge(self):
        # Flat-diagram edges (parent="1") keep waypoints as-is: no regression.
        ids = self._ids(self.SWIM)
        self.assertEqual(self.m.origin(ids["1"], ids), (0.0, 0.0))

    def test_swimlane_routed_around_vertex_clean(self):
        # Phantom: e1's S-relative waypoints misread as absolute used to cross C.
        r = self._check(self.SWIM)
        self.assertNotIn("edge 'e1' routes through", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_swimlane_through_vertex_still_warns(self):
        # True positive must survive the fix: e2 really cuts C in half.
        r = self._check(self.SWIM)
        self.assertIn("edge 'e2' routes through vertex 'C'", r.stdout)


class TestValidateFlowchartChecks(unittest.TestCase):
    """Decision-exit completeness and the ElementTree as_ keyword trap."""

    def _check(self, xml):
        with tempfile.NamedTemporaryFile("w", suffix=".drawio", delete=False) as f:
            f.write(xml)
            path = f.name
        try:
            return run("validate.py", path)
        finally:
            os.unlink(path)

    def _decision_page(self, n_exits):
        cells = [
            '<mxCell id="d" value="ok?" style="rhombus;whiteSpace=wrap;html=1;" vertex="1" parent="1">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>',
            '<mxCell id="n1" value="Y" vertex="1" parent="1">'
            '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell>',
            '<mxCell id="d1" edge="1" parent="1" source="d" target="n1">'
            '<mxGeometry relative="1" as="geometry"/></mxCell>',
        ]
        if n_exits >= 2:
            cells += [
                '<mxCell id="n2" value="N" vertex="1" parent="1">'
                '<mxGeometry x="200" y="120" width="80" height="40" as="geometry"/></mxCell>',
                '<mxCell id="d2" edge="1" parent="1" source="d" target="n2">'
                '<mxGeometry relative="1" as="geometry"/></mxCell>',
            ]
        return (
            '<mxfile><diagram name="P1"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(cells) +
            "</root></mxGraphModel></diagram></mxfile>"
        )

    def test_decision_with_single_exit_warns(self):
        # Dead branch: a decision diamond with no second outcome path.
        r = self._check(self._decision_page(1))
        self.assertIn("W-DECISION-EXIT", r.stdout)
        self.assertIn("decision 'd' has 1 distinct exit(s)", r.stdout)

    def test_decision_with_two_exits_clean(self):
        r = self._check(self._decision_page(2))
        self.assertNotIn("W-DECISION-EXIT", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_decision_targetless_edge_is_not_an_exit(self):
        # A second edge with source but no target must not count as an exit,
        # else the dead branch hides behind a dangling stub.
        xml = self._decision_page(1)[:-len("</root></mxGraphModel></diagram></mxfile>")]
        xml += (
            '<mxCell id="d2" edge="1" parent="1" source="d">'
            '<mxGeometry relative="1" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram></mxfile>"
        )
        r = self._check(xml)
        self.assertIn("W-DECISION-EXIT", r.stdout)
        self.assertIn("decision 'd' has 1 distinct exit(s)", r.stdout)

    AS_LEAK = (
        '<mxfile><diagram name="P1"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="n" vertex="1" parent="1">'
        '<mxGeometry x="0" y="0" width="80" height="40" as_="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def test_as_underscore_attribute_fails(self):
        # ElementTree turns an as_ kwarg into a literal as_= attribute which
        # draw.io ignores — must be an error, not silent breakage.
        r = self._check(self.AS_LEAK)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: [E-AS-LEAK]", r.stdout)
        self.assertIn("(fix:", r.stdout)


class TestImportersCli(unittest.TestCase):
    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_pyimports_edge(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "a.py"), "import b\n")
            self._write(os.path.join(d, "b.py"), "x = 1\n")
            r = run("pyimports.py", d)
            graph = json.loads(r.stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"a", "b"})
            self.assertEqual(
                graph["edges"],
                [
                    {
                        "source": "a",
                        "target": "b",
                        "provenance": {"path": "a.py", "line": 1},
                    }
                ],
            )
            # Per-node file provenance (relative to the scanned project dir).
            self.assertEqual(
                {n["id"]: n["provenance"]["path"] for n in graph["nodes"]},
                {"a": "a.py", "b": "b.py"},
            )

    def test_pyclasses_inheritance(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "m.py"), "class A: pass\nclass B(A): pass\n")
            r = run("pyclasses.py", d)
            graph = json.loads(r.stdout)
            self.assertEqual(len(graph["nodes"]), 2)
            self.assertEqual(graph["edges"], [{"source": "m.B", "target": "m.A"}])
            # No hard-coded colour anymore (coloured by group in autolayout).
            self.assertNotIn("style", graph["nodes"][0])

    @staticmethod
    def _write_bytes(path, data):
        with open(path, "wb") as f:
            f.write(data)

    def test_pyimports_reads_bom_and_coding_line(self):
        # A UTF-8 BOM (common from Windows editors) and a PEP 263 `# coding:`
        # line are valid Python; their modules' imports must still be edges.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "b.py"), "x = 1\n")
            self._write_bytes(os.path.join(d, "a.py"), b"\xef\xbb\xbfimport b\n")
            self._write_bytes(
                os.path.join(d, "c.py"),
                b'# -*- coding: latin-1 -*-\nimport b\nNAME = "caf\xe9"\n',
            )
            r = run("pyimports.py", d, "--no-reduce")
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual(
                [(e["source"], e["target"], e["provenance"]["line"]) for e in graph["edges"]],
                [("a", "b", 1), ("c", "b", 2)],
            )

    def test_pyimports_skips_an_undecodable_module(self):
        # Bytes that are not UTF-8 and no coding line: Python would refuse the
        # file, so it is skipped like a syntax error instead of ending the run.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "a.py"), "import b\n")
            self._write(os.path.join(d, "b.py"), "x = 1\n")
            self._write_bytes(os.path.join(d, "c.py"), b'import b\nNAME = "caf\xe9"\n')
            self._write_bytes(os.path.join(d, "d.py"), b"import b\x00\n")
            r = run("pyimports.py", d, "--no-reduce")
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual({n["id"] for n in graph["nodes"]}, {"a", "b", "c", "d"})
            self.assertEqual(
                [(e["source"], e["target"]) for e in graph["edges"]], [("a", "b")]
            )

    def test_pyclasses_reads_bom_and_coding_line(self):
        with tempfile.TemporaryDirectory() as d:
            self._write_bytes(
                os.path.join(d, "m.py"), b"\xef\xbb\xbfclass A: pass\nclass B(A): pass\n"
            )
            self._write_bytes(
                os.path.join(d, "n.py"),
                b'# coding: latin-1\nclass C: pass\nclass D(C): """caf\xe9"""\n',
            )
            self._write_bytes(os.path.join(d, "o.py"), b"class E: pass\n\x00\n")
            r = run("pyclasses.py", d)
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in graph["edges"]),
                [("m.B", "m.A"), ("n.D", "n.C")],
            )

    def test_python_importers_skip_installed_and_hidden_dirs(self):
        # A virtualenv in the project (uv and Poetry put one at .venv) holds
        # installed packages, not project modules: they must not become nodes,
        # as node_modules, vendor/ and target/ don't for the JS/Go/Rust importers.
        # A conda env also holds a copy of the standard library, and a Debian
        # package build stages the installed modules under dist-packages.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "a.py"), "import b\n")
            self._write(os.path.join(d, "b.py"), "class Base: pass\nclass Child(Base): pass\n")
            os.makedirs(os.path.join(d, "app"))
            self._write(os.path.join(d, "app", "c.py"), "from b import Child\nclass Leaf(Child): pass\n")
            installed = {
                ".venv/pyvenv.cfg": "home = /usr/bin\n",
                ".venv/lib/python3.12/site-packages/dep.py": "import b\nclass Base: pass\n",
                ".eggs/dep-1.0-py3.12.egg/dep.py": "class Base: pass\n",
                "env/pyvenv.cfg": "home = /usr/bin\n",
                "env/bin/activate_this.py": "import os\nclass Base: pass\n",
                "envs/dev/lib/python3.12/site-packages/six.py": "class Base: pass\n",
                "conda/conda-meta/history": "",
                "conda/lib/python3.12/abc.py": "class Base: pass\n",
                "node_modules/node-gyp/gyp/gyp_main.py": "import b\nclass Base: pass\n",
                "debian/python3-dep/usr/lib/python3/dist-packages/dep.py": "import b\nclass Base: pass\n",
            }
            for rel, text in installed.items():
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                self._write(os.path.join(d, rel), text)
            imports = json.loads(run("pyimports.py", d, "--no-reduce").stdout)
            self.assertEqual({n["id"] for n in imports["nodes"]}, {"a", "b", "app.c"})
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in imports["edges"]),
                [("a", "b"), ("app.c", "b")],
            )
            classes = json.loads(run("pyclasses.py", d, "--no-reduce").stdout)
            self.assertEqual(
                {n["id"] for n in classes["nodes"]}, {"b.Base", "b.Child", "app.c.Leaf"}
            )
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in classes["edges"]),
                [("app.c.Leaf", "b.Child"), ("b.Child", "b.Base")],
            )

    def test_jsimports_edge(self):
        # Node ids are the module basename without extension: a, b.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "a.js"), "import './b.js';\n")
            self._write(os.path.join(d, "b.js"), "export const x = 1;\n")
            r = run("jsimports.py", d)
            graph = json.loads(r.stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(len(graph["nodes"]), 2)
            self.assertEqual(ids, {"a", "b"})
            self.assertEqual(len(graph["edges"]), 1)
            self.assertEqual(graph["edges"][0], {"source": "a", "target": "b"})

    def test_jsimports_ignores_comments(self):
        # A ";" in a comment inside a multi-line import must not stop the
        # match before "from", and a commented-out import is not an edge.
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "a.ts"),
                "import { b } from './b';\n"
                "// import { old } from './old';\n"
                "/* Previously:\n"
                "import { old } from './old';\n"
                "*/\n"
                "import {\n"
                "  c, // the parser; see docs\n"
                "} from './c';\n"
                "const url = /https?:\\/\\//; import { d } from './d';\n",
            )
            for m in ("b", "c", "d", "old"):
                self._write(os.path.join(d, m + ".ts"), "export const x = 1;\n")
            r = run("jsimports.py", d, "--no-reduce")
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in graph["edges"]),
                [("a", "b"), ("a", "c"), ("a", "d")],
            )

    def test_jsimports_strip_comments(self):
        strip = load("jsimports").strip_comments
        cases = [
            ("import a from './a' // note\nx = 1", "import a from './a' \nx = 1"),
            ("import/* note */'./a'", "import './a'"),
            (
                "import {\n  a, /* one\ntwo */\n} from './a'",
                "import {\n  a,  \n} from './a'",
            ),
            # comment markers inside string and template literals stay
            ('u = "http://x/*y*/" // note', 'u = "http://x/*y*/" '),
            ("q = '\"' // note", "q = '\"' "),
            ("t = `a // b\n/* c */` // note", "t = `a // b\n/* c */` "),
            # an escaped quote does not end the string
            ('s = "say \\"//hi\\"" // note', 's = "say \\"//hi\\"" '),
            # an escaped slash in a regex literal is not a comment
            ("r = /https?:\\/\\//; // note", "r = /https?:\\/\\//; "),
            # an unclosed string ends at its line, so later comments still go
            ("s = 'open\nb = 1 // note", "s = 'open\nb = 1 "),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(strip(text), want)

    def test_goimports_edge(self):
        # Node ids are full import paths: example.com/m/<pkg>.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "go.mod"), "module example.com/m\n\ngo 1.21\n")
            os.mkdir(os.path.join(d, "a"))
            os.mkdir(os.path.join(d, "b"))
            self._write(
                os.path.join(d, "a", "a.go"),
                'package a\n\nimport _ "example.com/m/b"\n',
            )
            self._write(os.path.join(d, "b", "b.go"), "package b\n")
            r = run("goimports.py", d)
            graph = json.loads(r.stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(len(graph["nodes"]), 2)
            self.assertEqual(ids, {"example.com/m/a", "example.com/m/b"})
            self.assertEqual(len(graph["edges"]), 1)
            self.assertEqual(
                graph["edges"][0],
                {"source": "example.com/m/a", "target": "example.com/m/b"},
            )

    def test_goimports_ignores_comments(self):
        # A ")" in a comment inside the import block must not end the block,
        # and a commented-out import is not an edge.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "go.mod"), "module example.com/m\n\ngo 1.21\n")
            for pkg in ("a", "b", "c", "old"):
                os.mkdir(os.path.join(d, pkg))
            self._write(
                os.path.join(d, "a", "a.go"),
                "package a\n\n"
                "import (\n"
                '\t"fmt" // printing (stdlib)\n'
                '\t_ "example.com/m/b"\n'
                '\t// "example.com/m/old"\n'
                '\t"example.com/m/c"\n'
                ")\n\n"
                "/* Previously:\n"
                'import "example.com/m/old"\n'
                "*/\n\n"
                'func F() { fmt.Println("hi") }\n',
            )
            for pkg in ("b", "c", "old"):
                self._write(os.path.join(d, pkg, pkg + ".go"), f"package {pkg}\n")
            r = run("goimports.py", d, "--no-reduce")
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in graph["edges"]),
                [
                    ("example.com/m/a", "example.com/m/b"),
                    ("example.com/m/a", "example.com/m/c"),
                ],
            )

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_goimports_warns_on_unreadable_file(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "go.mod"), "w", encoding="utf-8") as f:
                f.write("module example.com/m\n")
            with open(os.path.join(d, "main.go"), "w", encoding="utf-8") as f:
                f.write("package main\n")
            os.symlink(os.path.join(d, "missing"), os.path.join(d, "gone.go"))
            r = run("goimports.py", d, "--no-reduce")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: skipped unreadable", r.stderr)
        self.assertIn("gone.go", r.stderr)

    def test_goimports_strip_comments(self):
        strip = load("goimports").strip_comments
        cases = [
            ('import "a" // note\nx := 1', 'import "a" \nx := 1'),
            ('import/* note */"a"', 'import "a"'),
            ('import (\n\t"a" /* one\ntwo */\n)', 'import (\n\t"a"  \n)'),
            # comment markers inside string, rune and raw literals stay
            ('u := "http://x/*y*/" // note', 'u := "http://x/*y*/" '),
            ("r := '\"' // note", "r := '\"' "),
            ("r := `a // b\n/* c */` // note", "r := `a // b\n/* c */` "),
            # an escaped quote does not end the string
            ('s := "say \\"//hi\\"" // note', 's := "say \\"//hi\\"" '),
            # an unclosed string ends at its line, so later comments still go
            ('s := "open\nb := 1 // note', 's := "open\nb := 1 '),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(strip(text), want)

    def test_tfimports_edge_and_icons(self):
        # Node ids are type.name; the lambda resolves to an official aws4 icon
        # and the referenced role becomes an edge.
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "main.tf"),
                'resource "aws_lambda_function" "fn" {\n'
                "  role = aws_iam_role.exec.arn  # comment\n"
                "}\n"
                'resource "aws_iam_role" "exec" {\n'
                '  name = "exec"\n'
                "}\n",
            )
            r = run("tfimports.py", d, "--no-reduce")
            graph = json.loads(r.stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"aws_lambda_function.fn", "aws_iam_role.exec"})
            self.assertEqual(
                graph["edges"],
                [{"source": "aws_lambda_function.fn", "target": "aws_iam_role.exec"}],
            )
            fn = next(n for n in graph["nodes"] if n["id"] == "aws_lambda_function.fn")
            self.assertIn("mxgraph.aws4", fn["style"])
            self.assertEqual(graph["ranksep"], 0.7)  # icon labels need spacing

    def test_tfimports_no_icons(self):
        # Without icons the type stays visible on the box (two-line label).
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "main.tf"), 'resource "aws_s3_bucket" "logs" {}\n'
            )
            graph = json.loads(run("tfimports.py", d, "--no-icons").stdout)
            self.assertEqual(graph["nodes"][0]["label"], "logs\naws_s3_bucket")
            self.assertNotIn("style", graph["nodes"][0])

    def test_tfimports_comment_markers_inside_strings(self):
        # "//" in a URL, "/*" in an S3 ARN glob and "#" in a tag are string
        # content: the reference in the URL stays an edge, and the "/*" no
        # longer swallows every block up to the later "*/" comment.
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "main.tf"),
                'resource "aws_lb" "main" {}\n'
                'resource "aws_route53_health_check" "web" {\n'
                '  resource_path = "https://${aws_lb.main.dns_name}/health"\n'
                "}\n"
                'resource "aws_s3_bucket" "logs" {}\n'
                'resource "aws_iam_policy" "read" {\n'
                '  policy = jsonencode({ Resource = "${aws_s3_bucket.logs.arn}/*" })\n'
                "}\n"
                'resource "aws_sqs_queue" "jobs" {\n'
                '  tags = { Name = "jobs#1" }\n'
                "}\n"
                'resource "aws_lambda_function" "worker" {\n'
                "  role = aws_iam_policy.read.arn\n"
                "  /* the queue it reads */\n"
                "  environment { variables = { Q = aws_sqs_queue.jobs.url } }\n"
                "}\n",
            )
            r = run("tfimports.py", d, "--no-icons", "--no-reduce")
            graph = json.loads(r.stdout)
            self.assertEqual(
                [n["id"] for n in graph["nodes"]],
                [
                    "aws_lb.main",
                    "aws_route53_health_check.web",
                    "aws_s3_bucket.logs",
                    "aws_iam_policy.read",
                    "aws_sqs_queue.jobs",
                    "aws_lambda_function.worker",
                ],
            )
            self.assertEqual(
                [(e["source"], e["target"]) for e in graph["edges"]],
                [
                    ("aws_iam_policy.read", "aws_s3_bucket.logs"),
                    ("aws_lambda_function.worker", "aws_iam_policy.read"),
                    ("aws_lambda_function.worker", "aws_sqs_queue.jobs"),
                    ("aws_route53_health_check.web", "aws_lb.main"),
                ],
            )

    def test_tfimports_heredoc_text_is_not_code(self):
        # "/*" in the script below opened a comment that ran to the end of the
        # file, and "//" cut the reference to the load balancer off its line.
        nodes, edges = self._tf_graph(
            {
                "main.tf": 'resource "aws_lb" "main" {}\n'
                'resource "aws_sqs_queue" "jobs" {}\n'
                'resource "aws_instance" "web" {\n'
                "  user_data = <<-EOF\n"
                "    cp /opt/app/* /srv/www\n"
                "    curl http://${aws_lb.main.dns_name}/health\n"
                "    echo 'location / {' > /etc/nginx/site.conf\n"
                "    # aws_sqs_queue.jobs is only mentioned here\n"
                "    cat > main.tf <<TF\n"
                'resource "aws_eip" "written_by_the_script" {\n'
                "    TF\n"
                "  EOF\n"
                "}\n"
                'resource "aws_eip" "web" {\n'
                "  instance = aws_instance.web.id\n"
                "}\n"
            }
        )
        self.assertEqual(
            set(nodes), {"aws_lb.main", "aws_sqs_queue.jobs", "aws_instance.web", "aws_eip.web"}
        )
        self.assertEqual(
            edges, {("aws_instance.web", "aws_lb.main"), ("aws_eip.web", "aws_instance.web")}
        )

    def test_tfimports_unclosed_heredoc_warns(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "main.tf"),
                'resource "aws_instance" "web" {\n  user_data = <<EOF\n    echo hi\n}\n'
                'resource "aws_eip" "web" { instance = aws_instance.web.id }\n',
            )
            r = run("tfimports.py", d, "--no-icons", "--no-reduce")
        self.assertIn("main.tf: heredoc <<EOF on line 2 is not closed", r.stderr)
        self.assertEqual(len(json.loads(r.stdout)["nodes"]), 2)

    def test_tfimports_heredoc_running_into_the_next_one_warns(self):
        # The first heredoc ends at the second one's marker, so the block
        # between them is gone: that must not happen silently.
        block = 'resource "aws_instance" "%s" {\n  user_data = <<EOF\n    echo hi\n%s}\n'
        with tempfile.TemporaryDirectory() as d:
            self._write(
                os.path.join(d, "main.tf"),
                block % ("a", "") + 'resource "aws_eip" "lost" {}\n' + block % ("b", "  EOF\n"),
            )
            r = run("tfimports.py", d, "--no-icons", "--no-reduce")
        self.assertIn("main.tf: heredoc <<EOF on line 2 has another <<EOF inside, on line 7", r.stderr)

    def _tf_graph(self, files, *flags):
        """({node id: label}, {(source, target)}) for {relative path: HCL text}."""
        with tempfile.TemporaryDirectory() as d:
            for path, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(d, path)), exist_ok=True)
                self._write(os.path.join(d, path), text)
            graph = json.loads(run("tfimports.py", d, "--no-reduce", *flags).stdout)
        return (
            {n["id"]: n["label"] for n in graph["nodes"]},
            {(e["source"], e["target"]) for e in graph["edges"]},
        )

    TF_ROLE = 'resource "aws_iam_role" "this" {}\n'
    TF_LAMBDA = 'resource "aws_lambda_function" "%s" { role = aws_iam_role.this.arn }\n'

    def test_tfimports_same_name_in_two_modules(self):
        # Each folder is its own module, so every `aws_iam_role.this` is a
        # separate role and a reference means the one in the same folder.
        files = {
            "main.tf": self.TF_ROLE + self.TF_LAMBDA % "root",
            "modules/api/iam.tf": self.TF_ROLE,
            "modules/api/main.tf": self.TF_LAMBDA % "api",
            "modules/worker/main.tf": self.TF_ROLE + self.TF_LAMBDA % "worker",
        }
        labels, edges = self._tf_graph(files, "--no-icons")
        self.assertEqual(
            labels,
            {
                "aws_iam_role.this": "this\naws_iam_role",
                "aws_lambda_function.root": "root\naws_lambda_function",
                "modules/api/aws_iam_role.this": "this\naws_iam_role\nmodules/api",
                "aws_lambda_function.api": "api\naws_lambda_function",
                "modules/worker/aws_iam_role.this": "this\naws_iam_role\nmodules/worker",
                "aws_lambda_function.worker": "worker\naws_lambda_function",
            },
        )
        self.assertEqual(
            edges,
            {
                ("aws_lambda_function.root", "aws_iam_role.this"),
                ("aws_lambda_function.api", "modules/api/aws_iam_role.this"),
                ("aws_lambda_function.worker", "modules/worker/aws_iam_role.this"),
            },
        )
        labels, _ = self._tf_graph(files)
        self.assertEqual(labels["modules/api/aws_iam_role.this"], "this\nmodules/api")

    def test_tfimports_same_module_call_in_two_environments(self):
        env = 'module "vpc" {}\nmodule "eks" { vpc_id = module.vpc.vpc_id }\n'
        labels, edges = self._tf_graph({"dev/main.tf": env, "prod/main.tf": env})
        self.assertEqual(
            labels,
            {
                "dev/module.vpc": "module vpc\ndev",
                "dev/module.eks": "module eks\ndev",
                "prod/module.vpc": "module vpc\nprod",
                "prod/module.eks": "module eks\nprod",
            },
        )
        self.assertEqual(
            edges,
            {("dev/module.eks", "dev/module.vpc"), ("prod/module.eks", "prod/module.vpc")},
        )

    def test_tfimports_ambiguous_reference_has_no_edge(self):
        # The role is not declared next to the lambda, and two other folders
        # have one: neither may stand in for it.
        _, edges = self._tf_graph(
            {
                "api/main.tf": self.TF_LAMBDA % "api",
                "auth/main.tf": self.TF_ROLE,
                "worker/main.tf": self.TF_ROLE,
            }
        )
        self.assertEqual(edges, set())

    def test_tfimports_unique_names_keep_plain_ids(self):
        labels, edges = self._tf_graph(
            {"api/main.tf": self.TF_LAMBDA % "api", "auth/main.tf": self.TF_ROLE},
            "--no-icons",
        )
        self.assertEqual(
            labels,
            {
                "aws_lambda_function.api": "api\naws_lambda_function",
                "aws_iam_role.this": "this\naws_iam_role",
            },
        )
        self.assertEqual(edges, {("aws_lambda_function.api", "aws_iam_role.this")})

    def test_tfimports_strip_comments(self):
        strip = load("tfimports").strip_comments
        cases = [
            ("a = 1 # note\nb = 2 // note\n", "a = 1 \nb = 2 \n"),
            ("a /* one\ntwo */ = 1", "a  = 1"),
            ('u = "http://x#y" # note', 'u = "http://x#y" '),
            # a string inside ${...} keeps its own "//"; braces nest inside ${...}
            (
                'u = "${replace(var.u, "https://", "")}" // note',
                'u = "${replace(var.u, "https://", "")}" ',
            ),
            (
                'm = "${merge({ a = 1 }, { b = "#c" })}" # note',
                'm = "${merge({ a = 1 }, { b = "#c" })}" ',
            ),
            # an escaped quote does not end the string; $${ is a literal, not ${
            ('s = "say \\"#hi\\"" # note', 's = "say \\"#hi\\"" '),
            ('s = "$${ // y" # note', 's = "$${ // y" '),
            # an unclosed string ends at its line, so later comments still go
            ('s = "open\nb = 1 # note', 's = "open\nb = 1 '),
            # heredoc text goes, its line breaks and ${...} / %{...} parts stay
            ("a = <<EOF\nx /* ${v.a} // {\nEOF\nb = 1 # note", "a = \n${v.a}\n\nb = 1 "),
            (
                "a = <<EOF\n%{ if v.a ~}\n# x\n%{ endif }\nEOF\n",
                "a = \n%{ if v.a ~}\n\n%{ endif }\n\n",
            ),
            ("a = <<EOF\n$${v.a} %%{ x } $$${v.b}\nEOF\n", "a = \n\n\n"),
            # the end marker stands alone on its line, at any indent
            (
                "a = <<-E-1\n  E-1 x\n${1}E-1\n /*\n\t E-1 \nb = 1",
                "a = \n\n${1}\n\n\nb = 1",
            ),
            # ${...} holds code: comments, quotes, braces, another heredoc
            (
                'a = <<EOF\n${f({ # }"\n  b = "}/*" /* }" */\n})} {\nEOF\n',
                'a = \n${f({ \n  b = "}/*" \n})}\n\n',
            ),
            (
                "a = <<EOF\n${f(<<EOF\n/* ${v.a}\nEOF\n)} /*\nEOF\nb = 1",
                "a = \n${f(\n${v.a}\n\n)}\n\nb = 1",
            ),
            # a stray quote ends with its line, not with the heredoc around it
            ('a = <<EOF\n${"x\n/*\nEOF\nb = 1', 'a = \n${"x\n\n\nb = 1'),
            # not heredocs
            (
                'a = "cat <<EOF"\nb = 1 # <<EOF\nc = 2\nEOF\n',
                'a = "cat <<EOF"\nb = 1 \nc = 2\nEOF\n',
            ),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(strip(text), want)

    K8S_LIST = {
        "kind": "List",
        "items": [
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "web", "namespace": "shop"},
                "spec": {"selector": {"app": "web"}},
            },
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "web", "namespace": "shop"},
                "spec": {
                    "template": {
                        "metadata": {"labels": {"app": "web", "tier": "fe"}},
                        "spec": {
                            "containers": [
                                {
                                    "name": "web",
                                    "image": "nginx",
                                    "envFrom": [{"configMapRef": {"name": "cfg"}}],
                                }
                            ]
                        },
                    }
                },
            },
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "cfg", "namespace": "shop"},
            },
        ],
    }

    def test_k8simports_json(self):
        # JSON input needs no PyYAML; selector match and configMap ref -> edges.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "all.json"), json.dumps(self.K8S_LIST))
            graph = json.loads(run("k8simports.py", d).stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(
                ids, {"shop/Service/web", "shop/Deployment/web", "shop/ConfigMap/cfg"}
            )
            edges = {(e["source"], e["target"]) for e in graph["edges"]}
            self.assertEqual(
                edges,
                {
                    ("shop/Service/web", "shop/Deployment/web"),
                    ("shop/Deployment/web", "shop/ConfigMap/cfg"),
                },
            )
            svc = next(n for n in graph["nodes"] if n["id"] == "shop/Service/web")
            self.assertIn("mxgraph.kubernetes", svc["style"])

    def test_k8simports_group_by_namespace(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "all.json"), json.dumps(self.K8S_LIST))
            graph = json.loads(run("k8simports.py", d, "--group").stdout)
            self.assertTrue(all(n["group"] == "shop" for n in graph["nodes"]))

    def test_k8simports_skips_json_it_cannot_parse(self):
        # A directory scan also finds JSON that is not a manifest, such as a
        # tsconfig.json with comments: skip it with a warning, not a traceback.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "all.json"), json.dumps(self.K8S_LIST))
            bad = os.path.join(d, "web", "tsconfig.json")
            os.makedirs(os.path.dirname(bad))
            self._write(bad, '{\n  // build options\n  "compilerOptions": {}\n}\n')
            r = run("k8simports.py", d)
            self.assertEqual(r.returncode, 0, r.stderr)
            ids = {n["id"] for n in json.loads(r.stdout)["nodes"]}
            self.assertEqual(
                ids, {"shop/Service/web", "shop/Deployment/web", "shop/ConfigMap/cfg"}
            )
            self.assertIn(f"warning: skipping {bad}", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_k8simports_skips_yaml_it_cannot_parse(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        # A Helm chart's templates are not YAML until they are rendered.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "all.json"), json.dumps(self.K8S_LIST))
            tpl = os.path.join(d, "chart", "templates", "deployment.yaml")
            os.makedirs(os.path.dirname(tpl))
            self._write(
                tpl,
                "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n"
                '  name: {{ include "app.fullname" . }}\n  labels:\n'
                '    {{- include "app.labels" . | nindent 4 }}\n',
            )
            r = run("k8simports.py", d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(json.loads(r.stdout)["nodes"]), 3)
            self.assertIn(f"warning: skipping {tpl}", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_k8simports_fails_when_every_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "tsconfig.json"), "{ // nope\n}")
            r = run("k8simports.py", d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("no Kubernetes objects found", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_composeimports_edges(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        compose = (
            "services:\n"
            "  api:\n    image: api:1\n    depends_on: [db]\n"
            "    volumes: ['uploads:/data', './src:/app']\n"
            "  db:\n    image: postgres:16\n"
            "volumes:\n  uploads:\n"
        )
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "docker-compose.yml"), compose)
            graph = json.loads(run("composeimports.py", d).stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"api", "db", "vol:uploads"})
            edges = {(e["source"], e["target"]) for e in graph["edges"]}
            # bind mount ./src is not a named volume -> no node, no edge
            self.assertEqual(edges, {("api", "db"), ("api", "vol:uploads")})
            api = next(n for n in graph["nodes"] if n["id"] == "api")
            self.assertEqual(api["label"], "api\napi:1")

    DOCKER = [
        {
            "Id": "a1",
            "Name": "/shop-web-1",
            "Config": {
                "Image": "nginx:1.27",
                "Labels": {
                    "com.docker.compose.project": "shop",
                    "com.docker.compose.service": "web",
                    "com.docker.compose.depends_on": "db:service_healthy:false",
                },
            },
            "NetworkSettings": {"Networks": {"shop_net": {}, "bridge": {}}},
            "Mounts": [],
        },
        {
            "Id": "a2",
            "Name": "/shop-db-1",
            "Config": {
                "Image": "postgres:16",
                "Labels": {
                    "com.docker.compose.project": "shop",
                    "com.docker.compose.service": "db",
                },
            },
            "NetworkSettings": {"Networks": {"shop_net": {}}},
            "Mounts": [
                {"Type": "volume", "Name": "pgdata", "Destination": "/data"},
                {"Type": "bind", "Source": "/etc/hosts", "Destination": "/etc/hosts"},
            ],
        },
    ]

    def test_dockerimports_live(self):
        # `docker inspect` array on stdin (-): depends_on resolves service->container;
        # built-in `bridge` network and the bind mount are dropped as noise.
        graph = json.loads(
            run("dockerimports.py", "-", input=json.dumps(self.DOCKER)).stdout
        )
        ids = {n["id"] for n in graph["nodes"]}
        self.assertEqual(ids, {"shop-web-1", "shop-db-1", "net:shop_net", "vol:pgdata"})
        edges = {(e["source"], e["target"]) for e in graph["edges"]}
        self.assertEqual(
            edges,
            {
                ("shop-web-1", "shop-db-1"),
                ("shop-web-1", "net:shop_net"),
                ("shop-db-1", "net:shop_net"),
                ("shop-db-1", "vol:pgdata"),
            },
        )
        web = next(n for n in graph["nodes"] if n["id"] == "shop-web-1")
        self.assertEqual(web["label"], "shop-web-1\nnginx:1.27")

    def test_dockerimports_group_by_project(self):
        graph = json.loads(
            run(
                "dockerimports.py", "-", "--group", input=json.dumps(self.DOCKER)
            ).stdout
        )
        containers = [
            n for n in graph["nodes"] if not n["id"].startswith(("net:", "vol:"))
        ]
        self.assertTrue(all(n["group"] == "shop" for n in containers))

    def _docker_edges(self, *containers):
        """Container->container edges for (name, project, service, depends_on) tuples."""
        data = []
        for name, project, service, depends in containers:
            labels = {
                "com.docker.compose.project": project,
                "com.docker.compose.service": service,
                "com.docker.compose.depends_on": depends,
            }
            labels = {k: v for k, v in labels.items() if v is not None}
            data.append({"Id": name, "Name": f"/{name}", "Config": {"Labels": labels}})
        graph = json.loads(run("dockerimports.py", "-", input=json.dumps(data)).stdout)
        return {(e["source"], e["target"]) for e in graph["edges"]}

    def test_dockerimports_depends_on_stays_in_its_project(self):
        # Two compose projects on one host may both have a `db` service.
        dep = "db:service_started:false"
        shop = [("shop-web-1", "shop", "web", dep), ("shop-db-1", "shop", "db", "")]
        blog = [("blog-web-1", "blog", "web", dep), ("blog-db-1", "blog", "db", "")]
        expected = {("shop-web-1", "shop-db-1"), ("blog-web-1", "blog-db-1")}
        self.assertEqual(self._docker_edges(*shop, *blog), expected)
        self.assertEqual(self._docker_edges(*blog, *shop), expected)

    def test_dockerimports_missing_dependency_has_no_edge(self):
        # shop's own db is not in the input: neither blog's `db` service nor a
        # blog container that is literally named `db` may stand in for it.
        web = ("shop-web-1", "shop", "web", "db:service_started:false")
        for other in ("blog-db-1", "db"):
            with self.subTest(other=other):
                self.assertEqual(
                    self._docker_edges(web, (other, "blog", "db", "")), set()
                )

    def test_dockerimports_depends_on_without_project_label(self):
        web = ("web", None, "web", "db:service_started:false")
        self.assertEqual(
            self._docker_edges(web, ("my-db", None, "db", None)), {("web", "my-db")}
        )
        self.assertEqual(
            self._docker_edges(web, ("db", None, None, None)), {("web", "db")}
        )

    TFSTATE = {
        "format_version": "1.0",
        "values": {
            "root_module": {
                "resources": [
                    {
                        "address": "aws_instance.web",
                        "mode": "managed",
                        "type": "aws_instance",
                        "name": "web",
                        "depends_on": ["aws_security_group.web"],
                        "values": {},
                    },
                    {
                        "address": "aws_security_group.web",
                        "mode": "managed",
                        "type": "aws_security_group",
                        "name": "web",
                        "values": {},
                    },
                    {
                        "address": "data.aws_ami.x",
                        "mode": "data",
                        "type": "aws_ami",
                        "name": "x",
                        "values": {},
                    },
                ],
                "child_modules": [
                    {
                        "address": "module.vpc",
                        "resources": [
                            {
                                "address": "module.vpc.aws_subnet.p[0]",
                                "mode": "managed",
                                "type": "aws_subnet",
                                "name": "p",
                                "index": 0,
                                "values": {},
                            },
                            {
                                "address": "module.vpc.aws_subnet.p[1]",
                                "mode": "managed",
                                "type": "aws_subnet",
                                "name": "p",
                                "index": 1,
                                "values": {},
                            },
                        ],
                    }
                ],
            }
        },
    }

    def test_tfstate_live(self):
        # `terraform show -json` on stdin: data sources excluded, depends_on edge,
        # count instances expanded, aws_instance -> official icon, module grouping.
        graph = json.loads(
            run(
                "tfstate.py",
                "-",
                "--group",
                "--no-reduce",
                input=json.dumps(self.TFSTATE),
            ).stdout
        )
        ids = {n["id"] for n in graph["nodes"]}
        self.assertEqual(
            ids,
            {
                "aws_instance.web",
                "aws_security_group.web",
                "module.vpc.aws_subnet.p[0]",
                "module.vpc.aws_subnet.p[1]",
            },
        )
        self.assertEqual(
            graph["edges"],
            [{"source": "aws_instance.web", "target": "aws_security_group.web"}],
        )
        ec2 = next(n for n in graph["nodes"] if n["id"] == "aws_instance.web")
        self.assertIn("mxgraph.aws4", ec2["style"])
        sub = next(n for n in graph["nodes"] if n["id"].endswith("p[0]"))
        self.assertEqual(sub["label"], "p[0]\naws_subnet")  # no icon -> type on box
        self.assertEqual(sub["group"], "module.vpc")

    def test_k8simports_stdin(self):
        # `kubectl get ... -o json | k8simports.py -` reads the live snapshot.
        graph = json.loads(
            run("k8simports.py", "-", input=json.dumps(self.K8S_LIST)).stdout
        )
        self.assertEqual(
            {n["id"] for n in graph["nodes"]},
            {"shop/Service/web", "shop/Deployment/web", "shop/ConfigMap/cfg"},
        )

    @staticmethod
    def _drawio(nodes, edges):
        """Minimal .drawio XML from (id, label) nodes and (src, tgt) edges."""
        cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
        for i, (cid, label) in enumerate(nodes):
            cells.append(
                f'<mxCell id="{cid}" value="{label}" vertex="1" parent="1" '
                f'style="rounded=1;"><mxGeometry x="{i * 200}" y="0" '
                'width="120" height="60" as="geometry"/></mxCell>'
            )
        for i, (s, t) in enumerate(edges):
            cells.append(
                f'<mxCell id="e{i}" edge="1" parent="1" source="{s}" '
                'target="{}"><mxGeometry relative="1" as="geometry"/></mxCell>'.format(
                    t
                )
            )
        return (
            '<mxfile><diagram name="P"><mxGraphModel><root>'
            + "".join(cells)
            + "</root></mxGraphModel></diagram></mxfile>"
        )

    @staticmethod
    def _status(style):
        for tag, hue in (
            ("added", "82b366"),
            ("removed", "b85450"),
            ("changed", "d79b00"),
            ("moved", "9673a6"),
            ("same", "999999"),
        ):
            if hue in style:
                return tag
        return "?"

    def test_drawiodiff_by_id(self):
        # api label moves (changed), cache removed, worker added, db unchanged.
        # The (api, worker) edge re-points (api, cache) — source kept, old target
        # removed, new target added — so it is orange "rerouted", not green.
        old = self._drawio(
            [("api", "api v1"), ("db", "db"), ("cache", "cache")],
            [("api", "db"), ("api", "cache")],
        )
        new = self._drawio(
            [("api", "api v2"), ("db", "db"), ("worker", "worker")],
            [("api", "db"), ("api", "worker")],
        )
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                ).stdout
            )
            status = {n["id"]: self._status(n["style"]) for n in graph["nodes"]}
            self.assertEqual(
                status,
                {"api": "changed", "db": "same", "cache": "removed", "worker": "added"},
            )
            estatus = {(e["source"], e["target"]): e["style"] for e in graph["edges"]}
            self.assertIn("999999", estatus[("api", "db")])  # same
            self.assertIn("b85450", estatus[("api", "cache")])  # removed
            self.assertIn("d79b00", estatus[("api", "worker")])  # rerouted

    def test_drawiodiff_incoming_repoint_is_rerouted(self):
        # Mirror of the case above, with the arrow the other way round: the
        # (cache, api) edge re-points to (worker, api) — target kept, old
        # source removed, new source added — so it is orange "rerouted" too.
        old = self._drawio(
            [("api", "api"), ("db", "db"), ("cache", "cache")],
            [("db", "api"), ("cache", "api")],
        )
        new = self._drawio(
            [("api", "api"), ("db", "db"), ("worker", "worker")],
            [("db", "api"), ("worker", "api")],
        )
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                ).stdout
            )
            estatus = {(e["source"], e["target"]): e["style"] for e in graph["edges"]}
            self.assertIn("999999", estatus[("db", "api")])  # same
            self.assertIn("b85450", estatus[("cache", "api")])  # removed
            self.assertIn("d79b00", estatus[("worker", "api")])  # rerouted

    @staticmethod
    def _drawio_pos(nodes, edges):
        """.drawio XML from (id, label, x, y) nodes and (src, tgt) edges."""
        cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
        for cid, label, x, y in nodes:
            cells.append(
                f'<mxCell id="{cid}" value="{label}" vertex="1" parent="1" '
                f'style="rounded=1;"><mxGeometry x="{x}" y="{y}" '
                'width="120" height="60" as="geometry"/></mxCell>'
            )
        for i, (s, t) in enumerate(edges):
            cells.append(
                f'<mxCell id="e{i}" edge="1" parent="1" source="{s}" '
                'target="{}"><mxGeometry relative="1" as="geometry"/></mxCell>'.format(
                    t
                )
            )
        return (
            '<mxfile><diagram name="P"><mxGraphModel><root>'
            + "".join(cells)
            + "</root></mxGraphModel></diagram></mxfile>"
        )

    def test_drawiodiff_moved(self):
        # Same label, same id, new coordinates -> violet "moved" (selectively).
        old = self._drawio_pos([("a", "a", 0, 0), ("b", "b", 200, 0)], [])
        new = self._drawio_pos([("a", "a", 0, 0), ("b", "b", 200, 300)], [])
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                ).stdout
            )
            status = {n["id"]: self._status(n["style"]) for n in graph["nodes"]}
            self.assertEqual(status, {"a": "same", "b": "moved"})

    def test_drawiodiff_relayout_is_not_movement(self):
        # Every matched node changed position -> the files come from different
        # layout runs; movement is layout noise, so all nodes stay "same".
        old = self._drawio_pos(
            [("a", "a", 0, 0), ("b", "b", 200, 0), ("c", "c", 400, 0)], []
        )
        new = self._drawio_pos(
            [("a", "a", 100, 100), ("b", "b", 300, 100), ("c", "c", 500, 100)], []
        )
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                ).stdout
            )
            status = {n["id"]: self._status(n["style"]) for n in graph["nodes"]}
            self.assertEqual(status, {"a": "same", "b": "same", "c": "same"})

    def test_drawiodiff_flip_is_rerouted(self):
        # (a,b) in old, (b,a) in new: the pair is shown once, orange, and the
        # reversed old edge is not double-counted as removed.
        old = self._drawio_pos([("a", "a", 0, 0), ("b", "b", 200, 0)], [("a", "b")])
        new = self._drawio_pos([("a", "a", 0, 0), ("b", "b", 200, 0)], [("b", "a")])
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                ).stdout
            )
            self.assertEqual(len(graph["edges"]), 1)
            self.assertEqual(
                (graph["edges"][0]["source"], graph["edges"][0]["target"]), ("b", "a")
            )
            self.assertIn("d79b00", graph["edges"][0]["style"])  # rerouted

    def test_drawiodiff_by_label(self):
        # ids differ across versions; --by-label matches on the visible text.
        old = self._drawio([("x1", "API"), ("x2", "DB")], [])
        new = self._drawio([("y9", "API"), ("y8", "Cache")], [])
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "old.drawio"), old)
            self._write(os.path.join(d, "new.drawio"), new)
            base = run(
                "drawiodiff.py",
                os.path.join(d, "old.drawio"),
                os.path.join(d, "new.drawio"),
            )
            # Without --by-label the random ids make everything add/remove.
            self.assertNotIn(
                "same",
                {self._status(n["style"]) for n in json.loads(base.stdout)["nodes"]},
            )
            graph = json.loads(
                run(
                    "drawiodiff.py",
                    os.path.join(d, "old.drawio"),
                    os.path.join(d, "new.drawio"),
                    "--by-label",
                ).stdout
            )
            status = {n["id"]: self._status(n["style"]) for n in graph["nodes"]}
            self.assertEqual(status, {"API": "same", "DB": "removed", "Cache": "added"})

    def test_timelapse_sample_indices(self):
        tl = load("timelapse")
        self.assertEqual(tl.sample_indices(3, 10), [0, 1, 2])  # fewer than n -> all
        self.assertEqual(tl.sample_indices(0, 5), [])
        picked = tl.sample_indices(20, 5)
        self.assertEqual(picked[0], 0)  # always first
        self.assertEqual(picked[-1], 19)  # always last
        self.assertEqual(len(picked), 5)
        self.assertEqual(picked, sorted(set(picked)))  # unique + ordered

    def test_timelapse_build_html_self_contained(self):
        tl = load("timelapse")
        frames = [
            (b"\x89PNG-old", "abc1234567", "2026-01-01", "init", 2, 1),
            (b"\x89PNG-new", "def7654321", "2026-02-02", "grow", 9, 12),
        ]
        html = tl.build_html(frames, "Evo")
        self.assertEqual(html.count("data:image/png;base64,"), 2)
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)  # no CDN/external refs
        for ctl in ('id="play"', 'id="scrub"', 'id="bar"'):
            self.assertIn(ctl, html)
        # the embedded frame payload carries per-commit counts
        self.assertIn('"n": 9', html)
        self.assertIn('"e": 12', html)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_timelapse_extract_tree_drops_symlinks(self):
        # Issue #175: a committed symlink must not be written into the work tree,
        # or an importer could read host files through it.
        tl = load("timelapse")
        with tempfile.TemporaryDirectory() as d:
            secret = os.path.join(d, "secret.py")
            with open(secret, "w") as f:
                f.write("import host_only\n")
            repo = os.path.join(d, "repo")
            os.mkdir(repo)
            with open(os.path.join(repo, "app.py"), "w") as f:
                f.write("import os\n")
            os.symlink(secret, os.path.join(repo, "abs_link.py"))
            os.symlink("../secret.py", os.path.join(repo, "rel_link.py"))
            os.symlink(d, os.path.join(repo, "dir_link"))
            git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run(["git", "init", "-q", repo], check=True)
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-qm", "init"], check=True)
            dest = os.path.join(d, "out")
            os.mkdir(dest)
            self.assertTrue(tl.extract_tree(repo, "HEAD", "", dest))
            self.assertTrue(os.path.isfile(os.path.join(dest, "app.py")))
            for name in ("abs_link.py", "rel_link.py", "dir_link"):
                self.assertFalse(os.path.lexists(os.path.join(dest, name)), name)

    def test_timelapse_safe_extract_drops_escaping_paths(self):
        tl = load("timelapse")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for name in ("ok/a.py", "../evil.py", "/tmp/abs_evil.py"):
                info = tarfile.TarInfo(name)
                info.size = 2
                tf.addfile(info, io.BytesIO(b"x\n"))
            link = tarfile.TarInfo("hard")
            link.type = tarfile.LNKTYPE
            link.linkname = "/etc/hosts"
            tf.addfile(link)
        buf.seek(0)
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "out")
            os.mkdir(dest)
            with tarfile.open(fileobj=buf) as tf:
                tl.safe_extract(tf, dest)
            self.assertTrue(os.path.isfile(os.path.join(dest, "ok", "a.py")))
            self.assertFalse(os.path.exists(os.path.join(d, "evil.py")))
            self.assertFalse(os.path.lexists(os.path.join(dest, "hard")))
            written = sorted(
                os.path.relpath(os.path.join(r, f), dest)
                for r, _, fs in os.walk(dest) for f in fs
            )
            self.assertEqual(written, [os.path.join("ok", "a.py")])

    # A container ("Tier") holding A + B, an ungrouped cylinder DB, one labeled edge.
    EXPLAIN_PAGE = (
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="grp" value="Tier" vertex="1" parent="1" style="group">'
        '<mxGeometry x="0" y="0" width="240" height="120" as="geometry"/></mxCell>'
        '<mxCell id="a" value="A" vertex="1" parent="grp" style="rounded=1;">'
        '<mxGeometry x="10" y="30" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="b" value="B" vertex="1" parent="grp" style="rounded=1;">'
        '<mxGeometry x="120" y="30" width="80" height="40" as="geometry"/></mxCell>'
        '<mxCell id="c" value="DB" vertex="1" parent="1" style="shape=cylinder3;">'
        '<mxGeometry x="400" y="0" width="80" height="80" as="geometry"/></mxCell>'
        '<mxCell id="e1" value="reads" edge="1" parent="1" source="a" target="c">'
        '<mxGeometry relative="1" as="geometry"/></mxCell>'
    )

    def test_explain_groups_shapes_relations(self):
        doc = (
            '<mxfile><diagram name="P1"><mxGraphModel><root>'
            + self.EXPLAIN_PAGE
            + "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "arch.drawio")
            self._write(path, doc)
            md = run("explain.py", path).stdout
            self.assertIn("### Components (3)", md)  # A, B, DB (grp is a container)
            self.assertIn("- **Tier**", md)  # container -> grouping heading
            self.assertIn("- A", md)
            self.assertIn("DB _data store_", md)  # cylinder -> data store
            self.assertIn("A —reads→ DB", md)  # labeled relation
            self.assertNotIn("- Tier _", md)  # container itself isn't a component

    def test_explain_stdout_uses_utf8_when_redirected(self):
        doc = (
            '<mxfile><diagram name="P1"><mxGraphModel><root>'
            + self.EXPLAIN_PAGE
            + "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "arch.drawio")
            self._write(path, doc)
            env = os.environ.copy()
            env.pop("PYTHONIOENCODING", None)
            proc = subprocess.run(
                [sys.executable, os.path.join(SCRIPTS, "explain.py"), path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("A —reads→ DB", proc.stdout)

    def test_explain_multipage(self):
        doc = (
            "<mxfile>"
            '<diagram name="P1"><mxGraphModel><root>'
            + self.EXPLAIN_PAGE
            + "</root></mxGraphModel></diagram>"
            '<diagram name="P2"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="x" value="Solo" vertex="1" parent="1" style="rounded=1;">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "multi.drawio")
            self._write(path, doc)
            md = run("explain.py", path).stdout
            self.assertIn("## Page 1: P1", md)
            self.assertIn("## Page 2: P2", md)
            self.assertIn("- Solo", md)

    def test_drawio2pptx_page_names(self):
        tp = load("drawio2pptx")
        doc = (
            "<mxfile>"
            '<diagram name="Context"><mxGraphModel><root></root></mxGraphModel></diagram>'
            '<diagram name="Containers"><mxGraphModel><root></root></mxGraphModel></diagram>'
            "</mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c4.drawio")
            self._write(path, doc)
            self.assertEqual(tp.page_names(path), ["Context", "Containers"])

    def test_drawio2pptx_png_size(self):
        tp = load("drawio2pptx")
        import struct

        blob = b"\x00" * 16 + struct.pack(">II", 1280, 720)  # IHDR w/h at [16:24]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.png")
            with open(path, "wb") as f:
                f.write(blob)
            self.assertEqual(tp.png_size(path), (1280, 720))

    def test_drawio2pptx_deck(self):
        import shutil

        if os.environ.get("DRAWIO_E2E") != "1":
            self.skipTest("set DRAWIO_E2E=1 to launch the desktop CLI")
        try:
            import pptx  # noqa: F401
        except ImportError:
            self.skipTest("python-pptx not installed")
        if not (load("drawio_cli").resolve_drawio() and shutil.which("dot")):
            self.skipTest("draw.io CLI / Graphviz not installed")
        graph = {
            "direction": "TB",
            "nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            "edges": [{"source": "a", "target": "b"}],
        }
        with tempfile.TemporaryDirectory() as d:
            gj = os.path.join(d, "g.json")
            self._write(gj, json.dumps(graph))
            dr = os.path.join(d, "g.drawio")
            self.assertEqual(run("autolayout.py", gj, "-o", dr).returncode, 0)
            out = os.path.join(d, "g.pptx")
            r = run("drawio2pptx.py", dr, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            from pptx import Presentation

            prs = Presentation(out)
            self.assertEqual(len(prs.slides), 1)

    # An edge line (pointer-events=stroke), an arrowhead + a shape (both =all).
    FLOW_SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
        '<rect x="0" y="0" width="20" height="20" fill="#fff" pointer-events="all"/>'
        '<path d="M 20 10 L 60 10" fill="none" stroke="#000" pointer-events="stroke"/>'
        '<path d="M 60 10 L 55 7 L 55 13 Z" fill="#000000" pointer-events="all"/>'
        "</svg>"
    )

    def test_svgflow_animates_only_edges(self):
        sf = load("svgflow")
        out, n = sf.animate(self.FLOW_SVG, 1.2, "6 4", reverse=False)
        self.assertEqual(n, 1)  # one edge line
        self.assertIn("@keyframes dio-flow", out)  # keyframes injected
        self.assertIn("stroke-dashoffset:-10", out)  # -(6+4) forward travel
        self.assertEqual(out.count('class="dio-flow"'), 1)
        # class is injected right after "<path " — only on the stroke edge
        self.assertIn('<path class="dio-flow" d="M 20 10', out)
        self.assertNotIn(
            '<path class="dio-flow" d="M 60 10', out
        )  # arrowhead untouched
        self.assertNotIn('class="dio-flow"', out.split("<rect", 1)[1].split("/>", 1)[0])

    def test_svgflow_reverse_flips_offset(self):
        sf = load("svgflow")
        out, _ = sf.animate(self.FLOW_SVG, 2, "8 2", reverse=True)
        self.assertIn("stroke-dashoffset:10", out)  # +(8+2), toward source

    def test_svg_export_embeds_images(self):
        # Without --embed-svg-images the CLI writes file:/// references to the
        # icon files inside the draw.io application bundle, so vendor icons
        # render only on the exporting machine. Assert the flag reaches argv.
        for name, call in (
            ("svgflow", lambda m: m.to_svg("d.drawio")),
            ("drawiohtml", lambda m: m.export_svg("d.drawio", 1, "out.svg")),
        ):
            with self.subTest(script=name):
                mod = load(name)
                seen = []

                def fake_run(argv, *a, **kw):
                    seen.append(argv)
                    return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

                real_run, mod.subprocess.run = mod.subprocess.run, fake_run
                real_resolve, mod.resolve_drawio = mod.resolve_drawio, lambda: "/fake/draw.io"
                try:
                    try:
                        call(mod)
                    except SystemExit:
                        pass  # export "fails"; argv is what matters
                finally:
                    mod.subprocess.run = real_run
                    mod.resolve_drawio = real_resolve

                self.assertTrue(seen, "the draw.io CLI was never invoked")
                argv = seen[0]
                self.assertIn("--embed-svg-images", argv)
                # The resolved absolute path goes to subprocess, never a bare
                # name: Windows only appends .exe and cannot run a .cmd shim.
                self.assertEqual(argv[:4], ["/fake/draw.io", "-x", "-f", "svg"])

    def test_drawio2mermaid_flowchart(self):
        # Reuses EXPLAIN_PAGE: container "Tier" with A/B, cylinder DB, edge a->c "reads".
        doc = (
            '<mxfile><diagram name="P1"><mxGraphModel><root>'
            + self.EXPLAIN_PAGE
            + "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "arch.drawio")
            self._write(path, doc)
            mmd = run("drawio2mermaid.py", path, "--direction", "TD").stdout
            self.assertTrue(mmd.startswith("flowchart TD"))
            self.assertIn("subgraph", mmd)
            self.assertIn('["Tier"]', mmd)  # container -> subgraph title
            self.assertIn('["A"]', mmd)
            self.assertIn('[("DB")]', mmd)  # cylinder -> database shape
            self.assertIn('-->|"reads"|', mmd)  # labeled edge

    def test_drawio2mermaid_multipage_fenced(self):
        doc = (
            "<mxfile>"
            '<diagram name="P1"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="x" value="Solo" vertex="1" parent="1" style="rounded=1;">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram>"
            '<diagram name="P2"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="y" value="Two" vertex="1" parent="1" style="rounded=1;">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "multi.drawio")
            self._write(path, doc)
            mmd = run("drawio2mermaid.py", path, "--fenced").stdout
            self.assertEqual(mmd.count("```mermaid"), 2)  # one fence per page
            self.assertIn("%% Page 2: P2", mmd)
            self.assertIn('["Solo"]', mmd)

    SQL = (
        "CREATE TABLE users (id INT PRIMARY KEY, email VARCHAR(255));\n"
        "CREATE TABLE orders (\n"
        "  id INT,\n"
        "  user_id INT NOT NULL REFERENCES users(id),\n"
        "  PRIMARY KEY (id),\n"
        "  CONSTRAINT fk FOREIGN KEY (user_id) REFERENCES users (id)\n"
        ");\n"
    )

    def test_sqlerd_tables_and_fks(self):
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "schema.sql"), self.SQL)
            graph = json.loads(run("sqlerd.py", d).stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"users", "orders"})
            orders = next(n for n in graph["nodes"] if n["id"] == "orders")
            self.assertIn("PK id: INT", orders["label"])
            self.assertIn("FK user_id: INT", orders["label"])
            # inline REFERENCES + the equivalent named constraint -> 2 edges
            for e in graph["edges"]:
                self.assertEqual((e["source"], e["target"]), ("orders", "users"))
                self.assertIn("ERmany", e["style"])  # crow's foot at the FK side

    def test_sqlerd_string_literals_do_not_move_foreign_keys(self):
        # "--" or ")" inside a quoted default must not eat the next column or
        # attach that column's REFERENCES to the defaulted column. Real
        # comments still must not create an edge.
        sql = """
        CREATE TABLE customers (id INTEGER PRIMARY KEY);
        CREATE TABLE orders (
          note TEXT DEFAULT 'it''s -- fine',
          customer_id INTEGER REFERENCES customers(id)
        );
        CREATE TABLE tickets (
          note VARCHAR(20) DEFAULT 'vip)',
          customer_id INTEGER REFERENCES customers(id)
        );
        CREATE TABLE commented (
          id INT PRIMARY KEY -- REFERENCES customers(id)
          /* REFERENCES customers(id) */
        );
        """
        tables = load("sqlerd").parse_tables(sql)
        self.assertEqual(
            tables["orders"]["columns"], [("note", "TEXT"), ("customer_id", "INTEGER")]
        )
        self.assertEqual(tables["orders"]["fks"], [("customer_id", "customers")])
        self.assertEqual(
            tables["tickets"]["columns"],
            [("note", "VARCHAR(20)"), ("customer_id", "INTEGER")],
        )
        self.assertEqual(tables["tickets"]["fks"], [("customer_id", "customers")])
        self.assertEqual(tables["commented"]["fks"], [])
        self.assertIn("id", tables["commented"]["pks"])

    def test_sqlerd_quoted_column_names_with_spaces(self):
        sql = """
        CREATE TABLE products (id INT PRIMARY KEY);
        CREATE TABLE orders (
          "Order Id" INTEGER NOT NULL,
          `Unit Price` DECIMAL(10,2),
          [Product Id] INT REFERENCES products(id),
          PRIMARY KEY ("Order Id")
        );
        """
        orders = load("sqlerd").parse_tables(sql)["orders"]
        self.assertEqual(
            orders["columns"],
            [("order id", "INTEGER"), ("unit price", "DECIMAL(10,2)"), ("product id", "INT")],
        )
        self.assertEqual(orders["pks"], {"order id"})
        self.assertEqual(orders["fks"], [("product id", "products")])

    def test_sqlerd_named_primary_key(self):
        parse = load("sqlerd").parse_tables
        for name in ("pk_lines", '"pk lines"', "`pk lines`", "[pk lines]", ""):
            with self.subTest(name=name):
                sql = ("CREATE TABLE lines (order_id INT, line_no INT, note TEXT,\n"
                       f"  constraint {name} PRIMARY KEY (order_id, line_no));")
                lines = parse(sql)["lines"]
                self.assertEqual(lines["pks"], {"order_id", "line_no"})
                self.assertEqual([c for c, _ in lines["columns"]],
                                 ["order_id", "line_no", "note"])

    def test_sqlerd_primary_key_options(self):
        parse = load("sqlerd").parse_tables
        for key in ("PRIMARY KEY CLUSTERED (order_id, line_no)",
                    "PRIMARY KEY NONCLUSTERED (order_id, line_no)",
                    "CONSTRAINT [PK_lines] PRIMARY KEY CLUSTERED\n"
                    "  ([order_id] ASC, [line_no] DESC)\n"
                    "  WITH (PAD_INDEX = OFF, FILLFACTOR = 80) ON [PRIMARY]",
                    "PRIMARY KEY USING BTREE (order_id, line_no)",
                    "PRIMARY KEY (`order_id`(10), line_no) USING BTREE"):
            with self.subTest(key=key):
                lines = parse("CREATE TABLE lines (order_id INT, line_no INT, note TEXT,\n"
                              f"  {key});")["lines"]
                self.assertEqual(lines["pks"], {"order_id", "line_no"})
                self.assertEqual([c for c, _ in lines["columns"]],
                                 ["order_id", "line_no", "note"])

    def test_sqlerd_other_named_constraints_are_not_primary_keys(self):
        t = load("sqlerd").parse_tables(
            "CREATE TABLE t (id INT, code INT, ref INT,\n"
            "  CONSTRAINT primary_code UNIQUE (code),\n"
            "  CONSTRAINT ck CHECK (code > 0),\n"
            "  CONSTRAINT fk FOREIGN KEY (ref) REFERENCES other (id));")["t"]
        self.assertEqual(t["pks"], set())
        self.assertEqual(t["fks"], [("ref", "other")])

    def test_sqlerd_quoted_column_name_is_not_a_keyword(self):
        sql = """
        CREATE TABLE notes (
          "Primary Key" TEXT,
          "references x" TEXT,
          "Due Date"DATE,
          id INT PRIMARY KEY
        );
        """
        notes = load("sqlerd").parse_tables(sql)["notes"]
        self.assertEqual(
            notes["columns"],
            [("primary key", "TEXT"), ("references x", "TEXT"), ("due date", "DATE"),
             ("id", "INT")],
        )
        self.assertEqual(notes["pks"], {"id"})
        self.assertEqual(notes["fks"], [])

    def test_seqlayout_geometry(self):
        spec = {
            "participants": [
                {"id": "a", "label": "A", "actor": True},
                {"id": "b", "label": "B"},
            ],
            "messages": [
                {"from": "a", "to": "b", "label": "call"},
                {"from": "b", "to": "b", "label": "work"},
                {"from": "b", "to": "a", "label": "done", "return": True},
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "seq.json")
            self._write(path, json.dumps(spec))
            out = os.path.join(d, "seq.drawio")
            r = run("seqlayout.py", path, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as fh:
                xml = fh.read()
            self.assertIn("umlActor", xml)  # actor header
            self.assertIn('parent="b"', xml)  # activation bar on b
            self.assertIn("endArrow=block", xml)  # sync arrow
            self.assertIn("strokeColor=#999999", xml)  # return arrow
            # the generated file passes the structural linter
            v = run("validate.py", out)
            self.assertEqual(v.returncode, 0, v.stdout)

    def test_c4_multipage_drilldown(self):
        import shutil

        if not shutil.which("dot"):
            self.skipTest("Graphviz dot not installed")
        spec = {
            "levels": [
                {
                    "name": "Context",
                    "elements": [
                        {"id": "u", "type": "person", "label": "User"},
                        {
                            "id": "sys",
                            "type": "system",
                            "label": "System",
                            "children": "Containers",
                        },
                    ],
                    "relations": [{"from": "u", "to": "sys", "label": "Uses"}],
                },
                {
                    "name": "Containers",
                    "elements": [
                        {
                            "id": "api",
                            "type": "container",
                            "label": "API",
                            "tech": "Go",
                        },
                        {"id": "db", "type": "database", "label": "DB"},
                    ],
                    "relations": [{"from": "api", "to": "db"}],
                },
            ]
        }
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c4.json")
            self._write(path, json.dumps(spec))
            out = os.path.join(d, "c4.drawio")
            r = run("c4.py", path, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as fh:
                xml = fh.read()
            self.assertEqual(xml.count("<diagram"), 2)
            self.assertIn('link="data:page/id,containers"', xml)  # drill-down
            self.assertIn("mxgraph.c4.person2", xml)
            self.assertIn("[Container: Go]", xml)
            v = run("validate.py", out)
            self.assertEqual(v.returncode, 0, v.stdout)

    def test_rustimports_edge(self):
        # Node ids are module paths (no crate-root file, so just a, b).
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "Cargo.toml"), '[package]\nname = "m"\n')
            os.mkdir(os.path.join(d, "src"))
            self._write(os.path.join(d, "src", "a.rs"), "use crate::b;\n")
            self._write(os.path.join(d, "src", "b.rs"), "pub fn f() {}\n")
            r = run("rustimports.py", d)
            graph = json.loads(r.stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(len(graph["nodes"]), 2)
            self.assertEqual(ids, {"a", "b"})
            self.assertEqual(len(graph["edges"]), 1)
            self.assertEqual(graph["edges"][0], {"source": "a", "target": "b"})

    def test_rustimports_ignores_comments_and_strings(self):
        # A ";" in a comment inside a brace group must not end the use, and a
        # commented-out use or one inside a string is not an edge.
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, "Cargo.toml"), '[package]\nname = "m"\n')
            os.mkdir(os.path.join(d, "src"))
            self._write(
                os.path.join(d, "src", "a.rs"),
                "use crate::{\n"
                "    b, // the parser; see docs\n"
                "    c,\n"
                "};\n"
                "// use crate::old;\n"
                "/* Previously:\n"
                "use crate::old;\n"
                "*/\n"
                'pub fn f() -> &\'static str { "use crate::old;" }\n',
            )
            for m in ("b", "c", "old"):
                self._write(os.path.join(d, "src", m + ".rs"), "pub fn f() {}\n")
            r = run("rustimports.py", d, "--no-reduce")
            self.assertEqual(r.returncode, 0, r.stderr)
            graph = json.loads(r.stdout)
            self.assertEqual(
                sorted((e["source"], e["target"]) for e in graph["edges"]),
                [("a", "b"), ("a", "c")],
            )

    def test_rustimports_strip_comments(self):
        strip = load("rustimports").strip_comments
        cases = [
            ("use crate::a; // note\nx", "use crate::a; \nx"),
            ("use/* note */crate::a;", "use crate::a;"),
            ("/// use crate::a;\n//! use crate::b;\nx", "\n\nx"),
            # block comments nest
            ("a /* x /* y */ use crate::b; */ c", "a   c"),
            # literals are emptied, so their markers and uses are not seen
            ('let u = "http://x/*y*/"; // note', 'let u = ""; '),
            ('let s = "say \\"//hi\\""; // note', 'let s = ""; '),
            ('let s = "a\nuse crate::b;\n"; c', 'let s = ""; c'),
            ('let s = r#"a "// b" c"#; // note', 'let s = ""; '),
            ('let s = br"a // b"; x', 'let s = b""; x'),
            ("let q = '\"'; // note", 'let q = ""; '),
            ("let q = '\\''; // note", 'let q = ""; '),
            # a lifetime is not a char literal; r in a name is not a raw string
            ("fn f<'a>(x: &'a str) // note", "fn f<'a>(x: &'a str) "),
            ('let r = bar("x"); // note', 'let r = bar(""); '),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(strip(text), want)

    def test_openapiimports_operations_and_schemas(self):
        spec = {
            "openapi": "3.0.0",
            "paths": {
                "/pets": {
                    "get": {
                        "tags": ["pets"],
                        "summary": "List",
                        "responses": {
                            "200": {
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/Pet"}
                                    }
                                }
                            }
                        },
                    },
                    "post": {
                        "tags": ["pets"],
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Pet"}
                                }
                            }
                        },
                        "responses": {"201": {"description": "ok"}},
                    },
                }
            },
            "components": {
                "schemas": {
                    "Pet": {
                        "properties": {"owner": {"$ref": "#/components/schemas/Owner"}}
                    },
                    "Owner": {"properties": {"id": {"type": "integer"}}},
                }
            },
        }
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "api.json")
            self._write(p, json.dumps(spec))
            graph = json.loads(run("openapiimports.py", p, "--group").stdout)
            ops = [n for n in graph["nodes"] if n["id"].startswith("op")]
            schemas = [n for n in graph["nodes"] if n["id"].startswith("S:")]
            self.assertEqual(len(ops), 2)
            self.assertEqual({n["id"] for n in schemas}, {"S:Pet", "S:Owner"})
            get = next(n for n in ops if n["label"].startswith("GET"))
            post = next(n for n in ops if n["label"].startswith("POST"))
            self.assertIn("fillColor=#dae8fc", get["style"])  # GET blue
            self.assertIn("fillColor=#d5e8d4", post["style"])  # POST green
            pairs = {(e["source"], e["target"]) for e in graph["edges"]}
            self.assertIn((get["id"], "S:Pet"), pairs)  # operation -> schema
            self.assertIn(("S:Pet", "S:Owner"), pairs)  # schema nesting
            self.assertEqual({n.get("group") for n in ops}, {"pets"})
            self.assertEqual(next(iter(schemas)).get("group"), "schemas")

    def test_openapiimports_no_schemas(self):
        spec = {
            "openapi": "3.0.0",
            "paths": {"/x": {"get": {"responses": {"200": {"description": "ok"}}}}},
            "components": {"schemas": {"Y": {"properties": {"z": {"type": "string"}}}}},
        }
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "api.json")
            self._write(p, json.dumps(spec))
            graph = json.loads(run("openapiimports.py", p, "--no-schemas").stdout)
            self.assertEqual(len(graph["nodes"]), 1)
            self.assertTrue(graph["nodes"][0]["id"].startswith("op"))
            self.assertEqual(graph["edges"], [])

    def test_protoimports_service_and_messages(self):
        proto = (
            "syntax = \"proto3\";\n"
            "package service.v1;\n"
            "message Req { string query = 1; }\n"
            "message Resp { int32 total = 1; }\n"
            "service SearchService {\n"
            "  rpc Search(Req) returns (Resp);\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "search.proto")
            self._write(p, proto)
            graph = json.loads(run("protoimports.py", p, "--group").stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"service.v1.SearchService", "service.v1.Req", "service.v1.Resp"})
            self.assertEqual(len(graph["edges"]), 2)
            self.assertEqual({n.get("group") for n in graph["nodes"]}, {"service.v1"})

    def test_graphqlerd_types_interfaces_and_enums(self):
        sdl = (
            "interface Node { id: ID! }\n"
            "type Product implements Node {\n"
            "  id: ID!\n"
            "  status: Status\n"
            "  reviews(first: Int): [Review!]!\n"
            "}\n"
            "type Review { body: String }\n"
            "enum Status { DRAFT PUBLISHED }\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "catalog.graphql")
            self._write(p, sdl)
            graph = json.loads(run("graphqlerd.py", p, "--group").stdout)
            ids = {n["id"] for n in graph["nodes"]}
            self.assertEqual(ids, {"Node", "Product", "Review", "Status"})
            edges = {(e["source"], e["target"], e["label"]) for e in graph["edges"]}
            self.assertIn(("Product", "Node", "implements"), edges)
            self.assertIn(("Product", "Review", "reviews"), edges)
            self.assertIn(("Product", "Status", "status"), edges)
            self.assertEqual({n.get("group") for n in graph["nodes"]}, {"catalog"})


class TestDrawioHtml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("drawiohtml")

    TWO_PAGE = (
        "<mxfile>"
        '<diagram id="pg1" name="Context"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<UserObject label="System" link="data:page/id,pg2" id="sys">'
        '<mxCell style="rounded=1;" vertex="1" parent="1">'
        '<mxGeometry x="40" y="40" width="120" height="60" as="geometry"/></mxCell>'
        "</UserObject></root></mxGraphModel></diagram>"
        '<diagram id="pg2" name="Container"><mxGraphModel><root>'
        '<mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="app" value="App" style="rounded=1;" vertex="1" parent="1">'
        '<mxGeometry x="40" y="40" width="120" height="60" as="geometry"/></mxCell>'
        "</root></mxGraphModel></diagram></mxfile>"
    )

    def test_rewrite_page_links(self):
        import io
        import xml.etree.ElementTree as ET

        tree = ET.parse(io.StringIO(self.TWO_PAGE))
        self.assertEqual(self.m.rewrite_page_links(tree), 1)
        links = [el.get("link") for el in tree.getroot().iter() if el.get("link")]
        self.assertEqual(links, ["#page-pg2"])

    def test_strip_prolog(self):
        svg = '<?xml version="1.0"?>\n<!DOCTYPE svg>\n<svg><g/></svg>'
        self.assertEqual(self.m.strip_prolog(svg), "<svg><g/></svg>")

    def test_build_html_self_contained(self):
        html = self.m.build_html(
            "t",
            [("pg1", "Context"), ("pg2", "Container")],
            ['<svg width="10" height="10"/>', '<svg width="10" height="10"/>'],
        )
        self.assertEqual(html.count('class="page"'), 2)
        self.assertIn('data-pgid="pg1"', html)
        self.assertIn('"name": "Container"', html)
        self.assertIn("#page-", html)  # link interception
        for banned in ("<script src=", "<link ", "@import", "https://cdn"):
            self.assertNotIn(banned, html)  # no external requests

    def test_viewer_end_to_end(self):
        import shutil

        if os.environ.get("DRAWIO_E2E") != "1":
            self.skipTest("set DRAWIO_E2E=1 to launch the desktop CLI")
        if not load("drawio_cli").resolve_drawio():
            self.skipTest("draw.io CLI not installed")
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "two.drawio")
            with open(src, "w", encoding="utf-8") as f:
                f.write(self.TWO_PAGE)
            out = os.path.join(d, "two.html")
            r = run("drawiohtml.py", src, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("2 pages", r.stderr)
            self.assertIn("1 drill-down link", r.stderr)
            with open(out, encoding="utf-8") as f:
                html = f.read()
            self.assertEqual(html.count("<svg"), 2)  # both pages inlined
            self.assertIn("#page-pg2", html)  # drill-down survived
            self.assertIn("data-cell-id", html)  # searchable cells


class TestHeatmap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("heatmap")

    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_ramp_hits_anchors(self):
        a = self.m.PALETTES["heat"]
        self.assertEqual(self.m.ramp(a, 0.0), "#57bb8a")  # low
        self.assertEqual(self.m.ramp(a, 0.5), "#ffd666")  # mid
        self.assertEqual(self.m.ramp(a, 1.0), "#e67c73")  # high

    def test_set_style_replaces_colours_once(self):
        s = self.m.set_style(
            "rounded=1;fillColor=#111111;strokeColor=#222222;", "#abcdef", "#123456"
        )
        self.assertIn("fillColor=#abcdef", s)
        self.assertIn("strokeColor=#123456", s)
        self.assertNotIn("#111111", s)
        self.assertEqual(s.count("fillColor="), 1)

    def test_load_metrics_csv_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            csvp = os.path.join(d, "m.csv")
            self._write(csvp, "service,ms\nweb,10\ndb,90\n")  # header auto-skipped
            self.assertEqual(self.m.load_metrics(csvp), {"web": 10.0, "db": 90.0})
            jp = os.path.join(d, "m.json")
            self._write(jp, '{"web":10,"db":90}')
            self.assertEqual(self.m.load_metrics(jp), {"web": 10.0, "db": 90.0})

    def test_recolors_matched_nodes(self):
        drawio = (
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="web" value="Web" style="rounded=1;fillColor=#dddddd;'
            'strokeColor=#999999;" vertex="1" parent="1">'
            '<mxGeometry x="200" y="40" width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="db" value="Database" style="rounded=1;fillColor=#dddddd;'
            'strokeColor=#999999;" vertex="1" parent="1">'
            '<mxGeometry x="360" y="40" width="80" height="40" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            dp, mp, out = (
                os.path.join(d, n) for n in ("a.drawio", "m.csv", "out.drawio")
            )
            self._write(dp, drawio)
            self._write(mp, "web,10\ndb,90\n")
            r = run("heatmap.py", dp, "-m", mp, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("2/2 metrics matched", r.stderr)
            import xml.etree.ElementTree as ET

            cells = {
                c.get("id"): c.get("style") or ""
                for c in ET.parse(out).getroot().iter("mxCell")
            }
            self.assertIn("fillColor=#57bb8a", cells["web"])  # min -> green
            self.assertIn("fillColor=#e67c73", cells["db"])  # max -> red
            self.assertIn("hm-title", cells)  # legend injected


FIXTURE_RELABEL = (
    '<mxfile><diagram id="p" name="Flow"><mxGraphModel><root>'
    '<mxCell id="0"/><mxCell id="1" parent="0"/>'
    '<mxCell id="a" value="Start" style="ellipse;" vertex="1" parent="1">'
    '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
    '<UserObject id="b" label="Web Server" link="https://x">'
    '<mxCell style="rounded=1;" vertex="1" parent="1">'
    '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell></UserObject>'
    '<mxCell id="e" value="go" style="endArrow=classic;" edge="1" parent="1" '
    'source="a" target="b"><mxGeometry relative="1" as="geometry"/></mxCell>'
    "</root></mxGraphModel></diagram></mxfile>"
)


class TestRelabel(unittest.TestCase):
    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_extract_and_apply_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            dp, lp, out = (
                os.path.join(d, n) for n in ("a.drawio", "l.json", "out.drawio")
            )
            self._write(dp, FIXTURE_RELABEL)
            r = run("relabel.py", dp, "--extract", "-o", lp)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(lp, encoding="utf-8") as fh:
                labels = json.load(fh)
            # page name + vertex value + UserObject label + edge label
            self.assertEqual(set(labels), {"Flow", "Start", "Web Server", "go"})
            labels.update(
                {"Start": "\u5f00\u59cb", "Web Server": "Web \u670d\u52a1\u5668"}
            )
            with open(lp, "w", encoding="utf-8") as fh:
                json.dump(labels, fh, ensure_ascii=False)
            r = run("relabel.py", dp, "--map", lp, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("4 labels replaced", r.stderr)
            with open(out, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("\u5f00\u59cb", text)
            self.assertIn("Web \u670d\u52a1\u5668", text)
            self.assertNotIn('value="Start"', text)
            # geometry untouched
            self.assertIn('x="200"', text)

    def test_unmatched_map_key_warns(self):
        with tempfile.TemporaryDirectory() as d:
            dp, lp, out = (
                os.path.join(d, n) for n in ("a.drawio", "l.json", "out.drawio")
            )
            self._write(dp, FIXTURE_RELABEL)
            self._write(lp, '{"Nope": "X"}')
            r = run("relabel.py", dp, "--map", lp, "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("matched no label", r.stderr)


class TestRestyle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("restyle")

    def test_hue_slot_mapping(self):
        palette = {
            k: {"fillColor": "#000000", "strokeColor": "#000000"}
            for k in (
                "primary",
                "success",
                "warning",
                "accent",
                "danger",
                "neutral",
                "secondary",
            )
        }
        self.assertEqual(self.m.hue_slot("#dae8fc", palette), "primary")  # blue
        self.assertEqual(self.m.hue_slot("#d5e8d4", palette), "success")  # green
        self.assertEqual(self.m.hue_slot("#f8cecc", palette), "danger")  # red
        self.assertEqual(self.m.hue_slot("#f5f5f5", palette), "neutral")  # grey

    def test_set_keys_replaces_and_appends(self):
        s = self.m.set_keys(
            "rounded=1;fillColor=#111111;", fillColor="#222222", fontFamily="Helvetica"
        )
        self.assertEqual(s.count("fillColor="), 1)
        self.assertIn("fillColor=#222222", s)
        self.assertIn("fontFamily=Helvetica", s)
        self.assertIn("rounded=1", s)

    def test_dark_preset_end_to_end(self):
        drawio = (
            '<mxfile><diagram id="p" name="P"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="svc" value="Svc" style="rounded=1;fillColor=#dae8fc;'
            'strokeColor=#6c8ebf;" vertex="1" parent="1">'
            '<mxGeometry x="0" y="0" width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="plain" value="Plain" style="rounded=1;" vertex="1" parent="1">'
            '<mxGeometry x="200" y="0" width="80" height="40" as="geometry"/></mxCell>'
            '<mxCell id="e" value="go" style="endArrow=classic;" edge="1" parent="1" '
            'source="svc" target="plain"><mxGeometry relative="1" as="geometry"/></mxCell>'
            "</root></mxGraphModel></diagram></mxfile>"
        )
        with tempfile.TemporaryDirectory() as d:
            dp, out = os.path.join(d, "a.drawio"), os.path.join(d, "out.drawio")
            with open(dp, "w", encoding="utf-8") as f:
                f.write(drawio)
            r = run("restyle.py", dp, "--preset", "dark", "-o", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            import xml.etree.ElementTree as ET

            tree = ET.parse(out)
            cells = {
                c.get("id"): c.get("style") or "" for c in tree.getroot().iter("mxCell")
            }
            self.assertIn("fillColor=#004870", cells["svc"])  # blue -> dark primary
            self.assertIn("fontColor=#f0f0f0", cells["svc"])
            self.assertNotIn(
                "fontColor=", cells["plain"]
            )  # default white fill kept dark text
            self.assertIn("strokeColor=#bbbbbb", cells["e"])  # edgeColor
            self.assertIn("labelBackgroundColor=none", cells["e"])
            model = tree.getroot().find(".//mxGraphModel")
            assert model is not None
            self.assertEqual(model.get("background"), "#1e1e1e")

    def test_unknown_preset_lists_builtins(self):
        with tempfile.TemporaryDirectory() as d:
            dp = os.path.join(d, "a.drawio")
            with open(dp, "w", encoding="utf-8") as f:
                f.write(FIXTURE_RELABEL)
            r = run("restyle.py", dp, "--preset", "nope")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("dark", r.stderr + r.stdout)


class TestCiImports(unittest.TestCase):
    @staticmethod
    def _write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def _need_yaml(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")

    ACTIONS = (
        "name: CI\n"
        "on: [push]\n"
        "jobs:\n"
        "  lint:\n    runs-on: ubuntu-latest\n    steps: [{run: make lint}]\n"
        "  test:\n    runs-on: ubuntu-latest\n"
        "    strategy:\n      matrix:\n        py: ['3.10', '3.11']\n"
        "    steps: [{run: pytest}]\n"
        "  deploy:\n    needs: [lint, test]\n"
        "    uses: org/shared/.github/workflows/deploy.yml@main\n"
    )

    GITLAB = (
        "stages: [build, test]\n"
        "compile:\n  stage: build\n  script: [make]\n"
        "unit:\n  stage: test\n  script: [make test]\n"
    )

    def test_gitlab_empty_needs_has_no_stage_edges(self):
        # `needs: []` starts a job right away, so it must not wait on the previous stage.
        self._need_yaml()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".gitlab-ci.yml")
            self._write(p, self.GITLAB + "lint:\n  stage: test\n  needs: []\n  script: [make lint]\n")
            graph = json.loads(run("ciimports.py", p).stdout)
            edges = {(e["source"].split("//")[1], e["target"].split("//")[1]) for e in graph["edges"]}
            self.assertEqual(edges, {("compile", "unit")})

    def test_actions_workflow(self):
        self._need_yaml()
        with tempfile.TemporaryDirectory() as d:
            self._write(os.path.join(d, ".github", "workflows", "ci.yml"), self.ACTIONS)
            graph = json.loads(run("ciimports.py", d).stdout)
            by_id = {n["id"]: n for n in graph["nodes"]}
            self.assertIn("ci//trigger", by_id)
            self.assertEqual(by_id["ci//trigger"]["label"], "on: push")
            self.assertIn("matrix \u00d72", by_id["ci//test"]["label"])
            self.assertIn("uses: deploy.yml@main", by_id["ci//deploy"]["label"])
            edges = {(e["source"], e["target"]) for e in graph["edges"]}
            self.assertIn(("ci//trigger", "ci//lint"), edges)  # no needs -> trigger
            self.assertIn(("ci//lint", "ci//deploy"), edges)
            self.assertIn(("ci//test", "ci//deploy"), edges)
            self.assertNotIn(("ci//trigger", "ci//deploy"), edges)  # has needs

    def _matrix_label(self, matrix):
        """The matrix line of a job whose `strategy:` holds this YAML, or None."""
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ci.yml")
            self._write(p, "on: push\njobs:\n  t:\n    runs-on: x\n    strategy: " + matrix + "\n")
            r = run("ciimports.py", p)
            self.assertEqual(r.returncode, 0, r.stderr)
            nodes = {n["id"]: n for n in json.loads(r.stdout)["nodes"]}
            return next((line for line in nodes["ci//t"]["label"].split("\n")
                         if line.startswith("matrix")), None)

    def test_matrix_size_follows_include_and_exclude(self):
        self._need_yaml()
        axes = "os: [linux, mac, win], node: [18, 20]"
        cases = [
            # include joins the combinations it does not contradict, else adds one
            (axes + ", include: [{os: win, node: 20, npm: 6}]", 6),
            (axes + ", include: [{coverage: true}]", 6),
            (axes + ", include: [{os: bsd, node: 20}]", 7),
            (axes + ", include: [{os: bsd}, {os: bsd}]", 8),
            ("include: [{py: '3.9'}, {py: '3.11'}]", 2),
            # exclude drops every combination it partly matches
            (axes + ", exclude: [{node: 18}]", 3),
            (axes + ", exclude: [{os: mac, node: 18}, {os: mac}]", 4),
            (axes + ", exclude: [{os: bsd}]", 6),
            # include runs after exclude, so it can add a combination back
            (axes + ", exclude: [{os: win}], include: [{os: win, node: 20}]", 5),
            # values compare the way `==` does in GitHub expressions
            (axes + ", exclude: [{os: Linux, node: '18'}]", 5),
            ("v: [{node: 18, npm: 9}, {node: 20, npm: 9}], exclude: [{v: {node: 18}}], "
             "include: [{v: {npm: 9}, x: 1}, {v: {npm: 8}}]", 2),
        ]
        for matrix, jobs in cases:
            with self.subTest(matrix=matrix):
                self.assertEqual(self._matrix_label("{matrix: {" + matrix + "}}"),
                                 f"matrix \u00d7{jobs}")
        self.assertIsNone(self._matrix_label("{matrix: {include: [{py: '3.9'}]}}"))

    def test_matrix_size_unknown_when_an_expression_decides(self):
        self._need_yaml()
        expr = "'${{ fromJSON(inputs.x) }}'"
        for strategy in (
            expr,
            "{matrix: " + expr + "}",
            "{matrix: {os: " + expr + ", node: [18, 20]}}",
            "{matrix: {os: [a, b], include: " + expr + "}}",
            "{matrix: {os: [a, b], exclude: " + expr + "}}",
            "{matrix: {os: [a, b], include: [" + expr + "]}}",
            "{matrix: {os: [a, b], exclude: [{os: " + expr + "}]}}",
            "{matrix: {os: [a, " + expr + "], include: [{os: b}]}}",
        ):
            with self.subTest(strategy=strategy):
                self.assertEqual(self._matrix_label(strategy), "matrix (dynamic)")
        # Still countable: nothing here depends on what the expression holds.
        for matrix in ("os: [a, " + expr + "]",
                       "os: [a, b], include: [{os: a, tag: " + expr + "}]",
                       "os: [a, " + expr + "], include: [{os: " + expr + ", tag: 1}]"):
            with self.subTest(matrix=matrix):
                self.assertEqual(self._matrix_label("{matrix: {" + matrix + "}}"),
                                 "matrix \u00d72")

    def test_gitlab_stage_dag(self):
        self._need_yaml()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".gitlab-ci.yml")
            self._write(p, self.GITLAB)
            graph = json.loads(run("ciimports.py", p).stdout)
            by_id = {n["id"]: n for n in graph["nodes"]}
            self.assertEqual(by_id[".gitlab-ci//unit"]["group"], "stage: test")
            edges = {(e["source"], e["target"]) for e in graph["edges"]}
            # no needs -> previous stage DAG
            self.assertEqual(edges, {(".gitlab-ci//compile", ".gitlab-ci//unit")})


if __name__ == "__main__":
    unittest.main()
