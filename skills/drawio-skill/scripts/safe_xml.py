#!/usr/bin/env python3
"""Parse XML while refusing DTD entity declarations.

`.drawio` files come from other people, and Expat before 2.4.0 (for example
the one behind macOS's /usr/bin/python3) expands nested entities without a
limit: a file under 1 KB can take gigabytes of memory. draw.io never writes
entity declarations, so any file that has one is refused before expansion.
A plain DOCTYPE stays allowed.

Refusals raise `ET.ParseError`, so callers handle them like malformed XML.

Usage:
    import safe_xml
    tree = safe_xml.parse(path)       # like ET.parse
    root = safe_xml.fromstring(text)  # like ET.fromstring
"""
import io
import xml.etree.ElementTree as ET
from xml.parsers import expat


class _PrologEnd(Exception):
    """The root element started, so no declaration can follow."""


def _refuse_entities(data):
    """Raise ET.ParseError if `data` (str or bytes) declares an entity."""
    def on_entity(name, *_):
        raise ET.ParseError(f"entity declarations are not allowed (<!ENTITY {name}>)")

    def on_start(*_):
        raise _PrologEnd

    parser = expat.ParserCreate()
    parser.EntityDeclHandler = on_entity
    parser.StartElementHandler = on_start
    try:
        parser.Parse(data, True)
    except (_PrologEnd, expat.ExpatError):
        pass    # malformed XML: the real parse below reports it


def fromstring(text):
    """`ET.fromstring` that refuses entity declarations."""
    _refuse_entities(text)
    return ET.fromstring(text)


def parse(path):
    """`ET.parse` for a file path that refuses entity declarations."""
    with open(path, "rb") as fh:
        data = fh.read()
    _refuse_entities(data)
    return ET.parse(io.BytesIO(data))
