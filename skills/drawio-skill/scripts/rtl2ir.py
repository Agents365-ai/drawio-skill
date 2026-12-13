#!/usr/bin/env python3
"""rtl2ir.py - Extract a block diagram (Diagram IR v1) from Verilog/SystemVerilog.

Stdlib-only, regex-based structural parser. It understands:
  * ANSI and non-ANSI port declarations (input/output/inout)
  * module instantiations with named (.port(net)), implicit (.port, .*) or
    positional connections
  * parameter overrides  #( ... )  (recorded as a node property)
  * multi-level hierarchy (--depth N): expanded instances become nested
    containers and nets are resolved across hierarchy boundaries

It does NOT elaborate generate blocks, interfaces/modports, macros or
`include files. For full elaboration use slang/verible and emit the same IR.

The default look is the monochrome "soc-mono" block-diagram style: white
rectangles, black 2px strokes, 18px font, block arrowheads, arc line jumps,
bidirectional arrows for request/response pairs, container titles at the
bottom. Override any style with --style-map.

Usage:
  python3 rtl2ir.py rtl/ --top soc_top -o soc.ir.json
  python3 rtl2ir.py rtl/ --top soc_top --depth 2 --dim 'u_dbg|u_rsv' \
      --style-map my_styles.json -o soc.ir.json
  python3 diagramctl.py build soc.ir.json --from ir --direction LR -o soc.drawio
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

KEYWORDS = {
    "module", "endmodule", "input", "output", "inout", "wire", "logic", "reg",
    "assign", "always", "always_ff", "always_comb", "always_latch", "initial",
    "if", "else", "case", "endcase", "begin", "end", "generate", "endgenerate",
    "for", "function", "endfunction", "task", "endtask", "localparam",
    "parameter", "typedef", "struct", "enum", "genvar", "integer", "return",
    "import", "export", "package", "endpackage", "interface", "endinterface",
    "assert", "assume", "cover", "property", "endproperty", "sequence",
    "endsequence", "default", "unique", "priority", "bit", "int", "signed",
    "unsigned", "posedge", "negedge", "or", "and", "not",
}

# --- soc-mono style (mirrors styles/built-in/soc-mono.json) ----------------
_BASE = "whiteSpace=wrap;html=1;rounded=0;fontSize=18;strokeWidth=2;fontColor=#000000;"
DEFAULT_STYLES = {
    # leaf instance of a module whose source was parsed
    "module": _BASE + "fillColor=#ffffff;strokeColor=#000000;",
    # instance of a module with no source (hard macro, vendor IP, PLL, SRAM)
    "blackbox": _BASE + "fillColor=#ffffff;strokeColor=#000000;dashed=1;",
    # de-emphasised neighbour block (matched by --dim)
    "dim": _BASE + "fillColor=#f5f5f5;strokeColor=#666666;fontColor=#333333;",
    # top-level ports
    "port_in": _BASE + "fillColor=#ffffff;strokeColor=#000000;fontSize=14;",
    "port_out": _BASE + "fillColor=#ffffff;strokeColor=#000000;fontSize=14;",
    "port_inout": _BASE + "fillColor=#ffffff;strokeColor=#000000;fontSize=14;dashed=1;",
    # hierarchy container (expanded instance); title at the bottom
    "container": _BASE + "fillColor=none;strokeColor=#000000;verticalAlign=bottom;align=center;",
    # edges
    "edge": ("edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;"
             "fontSize=14;strokeWidth=2;strokeColor=#000000;fontColor=#000000;"
             "endArrow=block;endFill=1;jumpStyle=arc;jumpSize=12;"),
    "edge_bidir": ("edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=1;"
                   "fontSize=14;strokeWidth=2;strokeColor=#000000;fontColor=#000000;"
                   "endArrow=block;endFill=1;startArrow=block;startFill=1;jumpStyle=arc;jumpSize=12;"),
}

# Port/net-name heuristics -> protocol label. First match wins; override with --protocol-map.
# Matched against port and net names; a name may end in a direction suffix (_i/_o/_io).
# AXI requires an 'axi' prefix so generic rdata/rvalid FIFO ports are not mislabelled.
_END = r"(?:_(?:i|o|io|n|ni|no|q|d))*$"
DEFAULT_PROTOCOLS = [
    (r"axi\w*_(?:aw|w|b|ar|r)(?:valid|ready|addr|data|id|len|size|burst|resp|last|strb|prot|lock|cache|qos|user)" + _END, "AXI4"),
    (r"(?:^|_)(?:paddr|psel|penable|pwrite|pwdata|prdata|pready|pslverr|pprot|pstrb)" + _END, "APB"),
    (r"(?:^|_)(?:haddr|htrans|hwrite|hsize|hburst|hwdata|hrdata|hready|hresp)" + _END, "AHB"),
    (r"(?:^|_)tl_[ad]_", "TL-UL"),
    (r"(?:^|_)(?:irq|intr|int)(?:_\w+)?$", "IRQ"),
    (r"(?:^|_)t(?:valid|ready|data|last|keep|user|id|dest)" + _END, "AXI-Stream"),
]

DIR_RE = re.compile(r"\b(input|output|inout)\b([^;,)]*?)\b([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*(?=[,;)=])")
MODULE_RE = re.compile(r"\bmodule\s+(?:automatic\s+|static\s+)?([A-Za-z_]\w*)(.*?)\bendmodule\b", re.S)
INST_RE = re.compile(
    r"(?:^|(?<=;)|(?<=\bend)|(?<=\bbegin))\s*([A-Za-z_]\w*)\s*(#\s*\((?:[^()]|\([^()]*\))*\))?\s*"
    r"([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*\(((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)\s*;",
    re.S,
)
NAMED_CONN_RE = re.compile(r"\.([A-Za-z_]\w*)\s*(\(\s*((?:[^()]|\([^()]*\))*)\s*\))?")
WIDTH_RE = re.compile(r"\[([^\]]+)\]")


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    text = re.sub(r"^\s*`.*$", " ", text, flags=re.M)      # drop preprocessor lines
    text = re.sub(r"\(\*.*?\*\)", " ", text, flags=re.S)   # attributes
    return text


def base_net(expr):
    """Reduce a connection expression to its base net name ('a_q[3:0]' -> 'a_q')."""
    expr = (expr or "").strip()
    if not expr or expr.startswith("'") or re.match(r"^\d", expr):
        return None  # constant / unconnected
    if expr.startswith("{"):
        return None  # concatenation: not resolved
    m = re.match(r"([A-Za-z_]\w*)", expr)
    return m.group(1) if m else None


def parse_connections(conns):
    conn = {}
    if re.search(r"\.\*", conns):
        conn[".*"] = True
    named = list(NAMED_CONN_RE.finditer(conns))
    if named:
        for m in named:
            port, paren, expr = m.group(1), m.group(2), m.group(3)
            conn[port] = port if paren is None else (expr or "")  # .port  vs  .port(expr)/.port()
    elif conns.strip():
        for idx, expr in enumerate(c.strip() for c in conns.split(",")):
            conn[idx] = expr
    return conn


def parse_modules(text):
    mods = {}
    for m in MODULE_RE.finditer(text):
        name, body = m.group(1), m.group(2)
        ports = {}
        for d in DIR_RE.finditer(body):
            direction, mid, pname = d.groups()
            if pname in KEYWORDS:
                continue
            w = WIDTH_RE.search(mid or "")
            ports.setdefault(pname, {"dir": direction, "width": w.group(1).strip() if w else "1"})
        header_ports = []
        hdr = re.search(r"\((.*?)\)\s*;", body, re.S)
        if hdr:
            for tok in hdr.group(1).split(","):
                ids = re.findall(r"[A-Za-z_]\w*", tok)
                if ids and ids[-1] not in KEYWORDS:
                    header_ports.append(ids[-1])
        header_end = body.find(";")
        insts = []
        for i in INST_RE.finditer(body[header_end + 1:] if header_end >= 0 else body):
            mtype, params, iname, _arr, conns = i.groups()
            if mtype in KEYWORDS or iname in KEYWORDS:
                continue
            insts.append({"type": mtype, "name": iname, "params": (params or "").strip(),
                          "conn": parse_connections(conns)})
        mods[name] = {"ports": ports, "order": header_ports, "insts": insts}
    return mods


def collect_sources(paths):
    files = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            files += sorted(x for x in p.rglob("*") if x.suffix in {".v", ".sv", ".vh", ".svh"})
        else:
            files.append(p)
    return files


def infer_protocol(nets, protocols):
    hits = defaultdict(int)
    for n in nets:
        for rx, proto in protocols:
            if rx.search(n):
                hits[proto] += 1
                break
    return max(hits, key=hits.get) if hits else None


class Builder:
    def __init__(self, mods, args):
        self.mods = mods
        self.args = args
        self.style = dict(DEFAULT_STYLES)
        if args.style_map:
            self.style.update(json.loads(Path(args.style_map).read_text()))
        self.skip = re.compile(args.skip_nets) if args.skip_nets else None
        self.clk_re = re.compile(args.clock_regex)
        self.dim = re.compile(args.dim) if args.dim else None
        protos = list(DEFAULT_PROTOCOLS)
        if args.protocol_map:
            protos = list(json.loads(Path(args.protocol_map).read_text()).items()) + protos
        self.protocols = [(re.compile(rx, re.I), p) for rx, p in protos]
        self.nodes = []
        # global net -> list of (node_id, role, local_name); role in drv/snk/bi
        self.net_ends = defaultdict(list)

    def skipped(self, net):
        return bool(self.skip and net and self.skip.search(net.rsplit(".", 1)[-1]))

    def add_end(self, gnet, node, role, local):
        if gnet and not self.skipped(gnet):
            self.net_ends[gnet].append((node, role, local))

    def resolve(self, inst, sub, scope, netmap):
        """Map each connected port of `inst` to (port, global_net, local_expr_net)."""
        conn = dict(inst["conn"])
        if conn.pop(".*", False) and sub:
            for pn in sub["ports"]:
                conn.setdefault(pn, pn)
        out = []
        for port, expr in conn.items():
            if isinstance(port, int):
                if not (sub and port < len(sub["order"])):
                    continue
                port = sub["order"][port]
            net = base_net(expr)
            if not net:
                continue
            gnet = netmap.get(net, f"{scope}{net}")
            out.append((port, gnet, net))
        return out

    def expand(self, mod_name, scope, group, netmap, depth):
        mod = self.mods[mod_name]
        for inst in mod["insts"]:
            sub = self.mods.get(inst["type"])
            conns = self.resolve(inst, sub, scope, netmap)
            path = f"{scope}{inst['name']}"
            nid = "u-" + path.replace(".", "-")
            label_name = inst["name"]
            if sub and depth > 1 and sub["insts"]:
                # Expand: the instance becomes a container; its ports alias parent nets.
                child_map = {port: gnet for port, gnet, _ in conns}
                child_group = (group + "/" if group else "") + f"{label_name} <{inst['type']}>"
                self.expand(inst["type"], f"{path}.", child_group, child_map, depth - 1)
                continue
            clocks = set()
            for port, gnet, local in conns:
                if self.clk_re.search(local):
                    clocks.add(local)
                pinfo = sub["ports"].get(port) if sub else None
                role = {"input": "snk", "output": "drv"}.get(pinfo["dir"], "bi") if pinfo else "bi"
                self.add_end(gnet, nid, role, port)
            if self.dim and self.dim.search(path):
                kind = "dim"
            else:
                kind = "module" if sub else "blackbox"
            node = {
                "id": nid,
                "label": f"{label_name}\n({inst['type']})",
                "kind": "service",
                "style": self.style.get(inst["type"], self.style[kind]),
                "width": 200, "height": 70,
                "properties": {"module": inst["type"], "path": path,
                               "clocks": ",".join(sorted(clocks))},
            }
            if inst["params"]:
                node["properties"]["params"] = re.sub(r"\s+", " ", inst["params"])[:200]
            g = group
            if self.args.group_by_clock and clocks:
                g = (g + "/" if g else "") + "domain: " + "+".join(sorted(clocks))
            if g:
                node["group"] = g
            self.nodes.append(node)

    def build(self, top):
        t = self.mods[top]
        if not self.args.no_top_ports:
            for pname, p in t["ports"].items():
                if self.skipped(pname):
                    continue
                nid = f"port-{pname}"
                kind = {"input": "port_in", "output": "port_out"}.get(p["dir"], "port_inout")
                w = p["width"]
                self.nodes.append({
                    "id": nid,
                    "label": pname if w == "1" else f"{pname} [{w}]",
                    "kind": "external",
                    "style": self.style[kind],
                    "width": 160, "height": 40,
                    "properties": {"direction": p["dir"], "width": w},
                })
                role = {"input": "drv", "output": "snk"}.get(p["dir"], "bi")
                self.add_end(pname, nid, role, pname)
        self.expand(top, "", "", {}, max(1, self.args.depth))
        return self.edges()

    def edges(self):
        # Directed connectivity: driver -> sink; bidirectional/unknown ends to everything.
        directed = defaultdict(list)
        for net, ends in self.net_ends.items():
            drv = [(n, l) for n, r, l in ends if r == "drv"]
            snk = [(n, l) for n, r, l in ends if r == "snk"]
            bi = [(n, l) for n, r, l in ends if r == "bi"]
            for s, sl in drv + bi:
                for d, dl in snk + bi:
                    if s != d:
                        directed[(s, d)].append((net.rsplit(".", 1)[-1], sl, dl))
        # Merge A->B and B->A (e.g. valid/data forward, ready backward) into one
        # bidirectional edge, as a block diagram draws a bus.
        out, done = [], set()
        for (s, d) in sorted(directed):
            if (s, d) in done:
                continue
            fwd = directed[(s, d)]
            rev = directed.get((d, s), [])
            done |= {(s, d), (d, s)}
            bidir = bool(rev) and not self.args.no_merge_bidir
            if rev and not bidir:
                done.discard((d, s))
                rev = []
            nets = sorted({n for n, _, _ in fwd + rev})
            ports = sorted({p for _, a, b in fwd + rev for p in (a, b)})
            proto = infer_protocol(ports + nets, self.protocols)
            if self.args.edge_labels == "protocol":
                label = proto or ""
            elif self.args.edge_labels == "nets":
                mx = self.args.max_label_nets
                label = ", ".join(nets[:mx]) + (" …" if len(nets) > mx else "")
            else:
                label = ""
            out.append({
                "id": f"{s}--{d}",
                "source": s,
                "target": d,
                "label": label,
                "kind": "data",
                "style": self.style["edge_bidir" if bidir else "edge"],
                "properties": {"nets": ",".join(nets), "protocol": proto or "",
                               "bidirectional": bidir},
            })
        return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sources", nargs="+", help="RTL files or directories")
    ap.add_argument("--top", help="top module (default: the module no one instantiates)")
    ap.add_argument("-o", "--output", default="-")
    ap.add_argument("--title")
    ap.add_argument("--depth", type=int, default=1,
                    help="hierarchy levels to expand (1 = children of top only)")
    ap.add_argument("--style-map", help="JSON {kind_or_module_name: drawio_style}; kinds: "
                    + ", ".join(DEFAULT_STYLES))
    ap.add_argument("--protocol-map", help="JSON {port_regex: protocol_label}, checked before built-ins")
    ap.add_argument("--edge-labels", choices=["protocol", "nets", "none"], default="protocol")
    ap.add_argument("--dim", help="regex on instance path; matches are drawn grey (neighbour blocks)")
    ap.add_argument("--no-merge-bidir", action="store_true",
                    help="keep A->B and B->A as two edges instead of one double-headed edge")
    ap.add_argument("--skip-nets", default=r"^(clk|rst)\w*$|_(clk|rst)_?n?i?$",
                    help="regex of nets hidden from edges (default hides clk/rst); '' keeps all")
    ap.add_argument("--clock-regex", default=r"clk", help="regex identifying clock nets")
    ap.add_argument("--group-by-clock", action="store_true", help="group instances by clock domain")
    ap.add_argument("--no-top-ports", action="store_true", help="omit top-level port nodes")
    ap.add_argument("--max-label-nets", type=int, default=3)
    args = ap.parse_args(argv)

    text = "\n".join(strip_comments(f.read_text(errors="replace")) for f in collect_sources(args.sources))
    mods = parse_modules(text)
    if not mods:
        sys.exit("rtl2ir: no modules found")
    top = args.top
    if not top:
        used = {i["type"] for m in mods.values() for i in m["insts"]}
        roots = [m for m in mods if m not in used]
        if len(roots) != 1:
            sys.exit(f"rtl2ir: cannot infer top, candidates: {roots}; pass --top")
        top = roots[0]
    if top not in mods:
        sys.exit(f"rtl2ir: top '{top}' not found; modules: {sorted(mods)}")
    b = Builder(mods, args)
    edges = b.build(top)
    ir = {
        "schema": "drawio-skill/diagram-ir/v1",
        "metadata": {"title": args.title or top, "group_style": b.style["container"]},
        "nodes": b.nodes,
        "edges": edges,
        "views": [],
    }
    out = json.dumps(ir, indent=2)
    if args.output == "-":
        print(out)
    else:
        Path(args.output).write_text(out + "\n")
        print(f"rtl2ir: top={top} nodes={len(ir['nodes'])} edges={len(edges)} -> {args.output}",
              file=sys.stderr)


if __name__ == "__main__":
    main()
