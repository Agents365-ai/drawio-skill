#!/usr/bin/env python3
"""Tests for safe_xml.py (XML parsing that refuses entity declarations).

Run from the repo root:
    python3 -m unittest tests.test_safe_xml -v
"""
import base64
import glob
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import xml.etree.ElementTree as ET
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "drawio-skill", "scripts")

# One harmless entity is enough: the declaration itself must be refused, so the
# tests never risk a real expansion on an old Expat.
ENTITY = ('<!DOCTYPE mxfile [<!ENTITY x "boom">]>'
          '<mxfile><diagram name="p">&x;</diagram></mxfile>')
MODEL = ('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
         '</root></mxGraphModel>')


def load(name):
    """Import a bundled script module by file path."""
    path = os.path.join(SCRIPTS, name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(script, *args):
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args],
                          capture_output=True, text=True)


class TestSafeXml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load("safe_xml")

    def parse_bytes(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.drawio")
            with open(path, "wb") as fh:
                fh.write(data)
            return self.m.parse(path).getroot()

    def test_entity_declarations_are_refused(self):
        cases = {
            "general": ENTITY,
            "unused": '<!DOCTYPE a [<!ENTITY x "y">]><a/>',
            "external": '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///nope">]><a/>',
            "parameter": '<!DOCTYPE a [<!ENTITY % x "y">]><a/>',
        }
        for name, text in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ET.ParseError, "entity declarations"):
                    self.m.fromstring(text)
                with self.assertRaisesRegex(ET.ParseError, "entity declarations"):
                    self.parse_bytes(text.encode())

    def test_utf16_cannot_hide_a_declaration(self):
        with self.assertRaisesRegex(ET.ParseError, "entity declarations"):
            self.parse_bytes(ENTITY.encode("utf-16"))

    def test_ordinary_files_still_parse(self):
        self.assertEqual(self.m.fromstring("<!DOCTYPE a><a>&lt;&#233;</a>").text, "<é")
        # "<!ENTITY" as text is not a declaration.
        self.assertEqual(self.m.fromstring("<a><![CDATA[<!ENTITY x>]]></a>").text,
                         "<!ENTITY x>")
        self.assertEqual(self.parse_bytes("<a>é</a>".encode("utf-16")).text, "é")

    def test_malformed_xml_and_missing_file(self):
        with self.assertRaises(ET.ParseError):
            self.m.fromstring("<a>")
        with self.assertRaises(ET.ParseError):
            self.m.fromstring("")
        with self.assertRaises(OSError):
            self.m.parse(os.path.join(ROOT, "no-such-file.drawio"))


class TestCallers(unittest.TestCase):
    def test_validate_reports_refusal(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.drawio")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(ENTITY)
            r = run("validate.py", path)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("entity declarations are not allowed", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_compressed_page_is_checked(self):
        def page(xml):
            c = zlib.compressobj(9, zlib.DEFLATED, -15)
            raw = c.compress(urllib.parse.quote(xml).encode()) + c.flush()
            el = ET.Element("diagram")
            el.text = base64.b64encode(raw).decode()
            return el
        decode_page = load("diagram_ir").decode_page
        self.assertIsNotNone(decode_page(page(MODEL)))
        self.assertIsNone(decode_page(page('<!DOCTYPE a [<!ENTITY x "y">]>' + MODEL)))

    def test_no_script_bypasses_safe_xml(self):
        bare = re.compile(r"\bET\.(?:parse|fromstring|iterparse|XML)\(")
        for path in glob.glob(os.path.join(SCRIPTS, "*.py")):
            name = os.path.basename(path)
            if name == "safe_xml.py":
                continue
            with open(path, encoding="utf-8") as fh:
                self.assertIsNone(bare.search(fh.read()), f"{name}: use safe_xml")


if __name__ == "__main__":
    unittest.main()
