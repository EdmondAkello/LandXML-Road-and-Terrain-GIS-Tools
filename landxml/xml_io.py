"""Reading, editing and writing LandXML trees, shared by Prepare and Combine (no QGIS)."""

from __future__ import annotations

import hashlib
import io
import os
import re
import xml.etree.ElementTree as ET  # nosec B405 - builds nodes; parsing uses hardened safe_xml

from .. import safe_xml
from . import tin_stream
from .common import child, local_name

MARKER = "LandXMLTools.Prepare"
UNITS = {"meter": "meter", "metre": "meter", "foot": "foot", "internationalfoot": "foot", "ussurveyfoot": "usSurveyFoot"}


SOURCE_ATTRIBUTE = "landxmltools_source"
_SPLICE = re.compile(rb"@@LANDXMLTOOLS-SPLICE-(\d+)@@")
_ENCODING = re.compile(rb"""encoding\s*=\s*["']([A-Za-z0-9._-]+)["']""")
_PREFIXED = re.compile(rb"<\s*[A-Za-z_][\w.-]*:")


def _builder():
    return ET.TreeBuilder(insert_comments=True, insert_pis=True)


def read_tree(path):
    """The file as a tree for rewriting. TIN ``Pnts``/``Faces``/``Contours`` contents are left in
    the file (the elements carry their byte span), so a multi-gigabyte survey costs no memory;
    ``write_tree`` copies those bytes back unchanged. Files where that is not safe (UTF-16,
    a non-UTF-8 declared encoding, or prefixed elements inside the blocks) are parsed whole."""
    with open(path, "rb") as probe:
        head = probe.read(512)
    declared = _ENCODING.search(head.split(b"?>", 1)[0]) if head.lstrip().startswith(b"<?xml") else None
    encoding = declared.group(1).decode("ascii").lower().replace("_", "-") if declared else "utf-8"
    reader = tin_stream.open_skeleton(path) if encoding in ("utf-8", "utf8", "us-ascii", "ascii") else None
    if reader is None:
        return safe_xml.parse(path, builder=_builder()).getroot()
    try:
        root = safe_xml.parse(reader, builder=_builder()).getroot()
    finally:
        reader.close()
    spans = [node for node in root.iter() if isinstance(node.tag, str) and tin_stream.SPAN_ATTRIBUTE in node.attrib]
    with open(path, "rb") as stream:
        for node in spans:
            start, _end = tin_stream.span_of(node)
            stream.seek(start)
            if _PREFIXED.search(stream.read(4096)):
                return safe_xml.parse(path, builder=_builder()).getroot()
            node.set(SOURCE_ATTRIBUTE, path)
    return root


def write_tree(root, stream):
    """Serialize ``root`` to the binary ``stream``, copying elided TIN blocks from their source files."""
    splices = []
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        span = node.attrib.pop(tin_stream.SPAN_ATTRIBUTE, None)
        source = node.attrib.pop(SOURCE_ATTRIBUTE, None)
        if span and source:
            start, end = (int(value) for value in span.split(":"))
            node.text = f"@@LANDXMLTOOLS-SPLICE-{len(splices)}@@"
            splices.append((source, start, end))
    if not splices:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
        return
    buffer = io.BytesIO()
    ET.ElementTree(root).write(buffer, encoding="utf-8", xml_declaration=True)
    data = buffer.getvalue()
    pieces = _SPLICE.split(data)
    if len(pieces) != 2 * len(splices) + 1:
        raise ValueError("Could not write the LandXML file: a TIN block marker is ambiguous.")
    handles = {}
    try:
        for k, piece in enumerate(pieces):
            if k % 2 == 0:
                stream.write(piece)
                continue
            source, start, end = splices[int(piece)]
            if source not in handles:
                handles[source] = open(source, "rb")
            handle = handles[source]
            handle.seek(start)
            remaining = end - start
            while remaining:
                chunk = handle.read(min(remaining, 8 << 20))
                if not chunk:
                    raise ValueError(f"'{os.path.basename(source)}' changed while it was being read.")
                stream.write(chunk)
                remaining -= len(chunk)
    finally:
        for handle in handles.values():
            handle.close()


def metadata(node):
    for feature in node:
        if local_name(feature.tag) == "Feature" and feature.get("name") == MARKER:
            return {item.get("label"): item.get("value") for item in feature if local_name(item.tag) == "Property"}
    return {}


def add_node(parent, tag, attributes=None, text=None):
    namespace = parent.tag.split("}")[0] + "}" if parent.tag.startswith("{") else ""
    node = ET.SubElement(parent, namespace + tag, attributes or {})
    node.text = text
    if tag != "Feature":
        first_feature = next((i for i, item in enumerate(parent) if local_name(item.tag) == "Feature"), None)
        if first_feature is not None:
            parent.remove(node)
            parent.insert(first_feature, node)
    return node


def mark(node, **values):
    feature = add_node(node, "Feature", {"name": MARKER})
    for key, value in values.items():
        add_node(feature, "Property", {"label": key, "value": str(value)})


def write_units(root, horizontal, vertical):
    units = child(root, "Units")
    if units is None:
        units = add_node(root, "Units")
        root.remove(units)
        root.insert(0, units)
    declaration = next((node for node in units if local_name(node.tag) in ("Metric", "Imperial")), None)
    if declaration is None:
        metric = horizontal == "meter"
        declaration = add_node(units, "Metric" if metric else "Imperial", {
            "areaUnit": "squareMeter" if metric else "squareFoot",
            "volumeUnit": "cubicMeter" if metric else "cubicFeet",
        })
    if not declaration.get("linearUnit"):
        declaration.set("linearUnit", horizontal)
    if not declaration.get("verticalLinearUnit"):
        declaration.set("verticalLinearUnit", vertical)


def adopt_namespace(node, root):
    """Move a copied element's LandXML tags to the namespace of ``root``; foreign tags are left alone."""
    source = node.tag.rsplit("}", 1)[0] + "}" if node.tag.startswith("{") else ""
    target = root.tag.rsplit("}", 1)[0] + "}" if root.tag.startswith("{") else ""
    if source == target:
        return node
    for item in node.iter():
        if isinstance(item.tag, str) and (item.tag.startswith(source) if source else not item.tag.startswith("{")):
            item.tag = target + local_name(item.tag)
    return node


def tin_digest(vertices, faces):
    """Fingerprint of a TIN as read (vertices and visible faces, in file order)."""
    digest = hashlib.sha256()
    digest.update(vertices)
    digest.update(faces)
    return digest.hexdigest()
