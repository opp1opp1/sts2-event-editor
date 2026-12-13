"""Read type and member signatures out of a .NET assembly (sts2.dll, BaseLib,
other mods) without .NET installed, using the `dnfile` package plus a small
ECMA-335 signature decoder. Used to:

- tell the AI the *current* shape of a game type the broken mod uses,
- find where a missing type went (same name, other namespace) or what a
  removed member was probably renamed to,
- check Harmony patch targets that the compiler can't check (string names).
"""
from __future__ import annotations

import difflib
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    import dnfile  # type: ignore
except ImportError:  # pragma: no cover - reported to the user instead
    dnfile = None

PRIM = {0x01: "void", 0x02: "bool", 0x03: "char", 0x04: "sbyte", 0x05: "byte", 0x06: "short",
        0x07: "ushort", 0x08: "int", 0x09: "uint", 0x0A: "long", 0x0B: "ulong", 0x0C: "float",
        0x0D: "double", 0x0E: "string", 0x16: "TypedReference", 0x18: "nint", 0x19: "nuint",
        0x1C: "object"}


def available() -> bool:
    return dnfile is not None


# --------------------------------------------------------------- model

@dataclass
class Method:
    name: str
    params: list[tuple[str, str]]           # (type, name)
    ret: str
    static: bool = False
    access: str = "public"
    generic: int = 0

    def sig(self) -> str:
        g = f"<{','.join('T' + str(i) for i in range(self.generic))}>" if self.generic else ""
        ps = ", ".join(f"{t} {n}".strip() for t, n in self.params)
        mods = ("static " if self.static else "") + (self.access + " " if self.access != "public" else "")
        return f"{mods}{self.ret} {self.name}{g}({ps})"


@dataclass
class TypeInfo:
    namespace: str
    name: str                                # nested: Outer/Inner
    kind: str = "class"
    base: str = ""
    access: str = "public"
    methods: list[Method] = field(default_factory=list)
    fields: list[tuple[str, str, bool, str]] = field(default_factory=list)   # (name, type, static, access)
    properties: list[tuple[str, str]] = field(default_factory=list)          # (name, type)

    @property
    def full(self) -> str:
        return f"{self.namespace}.{self.name}" if self.namespace else self.name

    @property
    def simple(self) -> str:
        return self.name.split("/")[-1].split("`")[0]

    def member_names(self) -> set[str]:
        return ({m.name for m in self.methods} | {f[0] for f in self.fields} |
                {p[0] for p in self.properties})

    def describe(self, limit: int = 120) -> str:
        """C#-like summary for the AI prompt."""
        out = [f"{self.kind} {self.full}" + (f" : {self.base}" if self.base else "")]
        for n, t in self.properties[:limit]:
            out.append(f"  property {t} {n}")
        for n, t, st, acc in self.fields[:limit]:
            if n.startswith("<"):
                continue
            out.append(f"  field {'static ' if st else ''}{'' if acc == 'public' else acc + ' '}{t} {n}")
        shown = 0
        for m in self.methods:
            if m.name.startswith(("get_", "set_", "add_", "remove_", "<")) or m.name == ".cctor":
                continue
            out.append("  " + m.sig())
            shown += 1
            if shown >= limit:
                out.append("  ...")
                break
        return "\n".join(out)


class SigReader:
    def __init__(self, data: bytes, asm: "Assembly"):
        self.b, self.i, self.asm = data, 0, asm

    def u8(self) -> int:
        v = self.b[self.i]
        self.i += 1
        return v

    def cuint(self) -> int:
        b0 = self.u8()
        if b0 & 0x80 == 0:
            return b0
        if b0 & 0xC0 == 0x80:
            return ((b0 & 0x3F) << 8) | self.u8()
        return ((b0 & 0x1F) << 24) | (self.u8() << 16) | (self.u8() << 8) | self.u8()

    def typedeforref(self) -> str:
        v = self.cuint()
        return self.asm.type_name_of(v & 3, v >> 2)

    def type(self) -> str:
        t = self.u8()
        if t in PRIM:
            return PRIM[t]
        if t in (0x1F, 0x20):           # custom modifiers (e.g. modreq IsExternalInit)
            self.typedeforref()
            return self.type()
        if t == 0x45:                   # pinned
            return self.type()
        if t == 0x0F:
            return self.type() + "*"
        if t == 0x10:
            return "ref " + self.type()
        if t in (0x11, 0x12):
            return self.typedeforref()
        if t == 0x13:
            return f"T{self.cuint()}"
        if t == 0x1E:
            return f"M{self.cuint()}"
        if t == 0x1D:
            return self.type() + "[]"
        if t == 0x14:
            el = self.type()
            rank = self.cuint()
            for _ in range(self.cuint()):
                self.cuint()
            for _ in range(self.cuint()):
                self.cuint()
            return el + "[" + "," * (rank - 1) + "]"
        if t == 0x15:
            self.u8()
            base = self.typedeforref().split("`")[0]
            args = [self.type() for _ in range(self.cuint())]
            return f"{base}<{', '.join(args)}>"
        if t == 0x1B:
            self.method_sig()
            return "delegate*"
        if t == 0x41:
            return self.type()
        return f"?{t:02x}"

    def method_sig(self) -> tuple[bool, int, str, list[str]]:
        cc = self.u8()
        gen = self.cuint() if cc & 0x10 else 0
        n = self.cuint()
        ret = self.type()
        ps = [self.type() for _ in range(n)]
        return bool(cc & 0x20), gen, ret, ps


def _blob(x) -> bytes:
    if x is None:
        return b""
    v = getattr(x, "value", x)
    return bytes(v) if v is not None else b""


def _s(x) -> str:
    v = getattr(x, "value", x)
    return "" if v is None else str(v)


def _access_m(fl) -> str:
    if getattr(fl, "mdPublic", False):
        return "public"
    if getattr(fl, "mdFamily", False) or getattr(fl, "mdFamORAssem", False):
        return "protected"
    if getattr(fl, "mdAssem", False):
        return "internal"
    return "private"


def _access_f(fl) -> str:
    if getattr(fl, "fdPublic", False):
        return "public"
    if getattr(fl, "fdFamily", False) or getattr(fl, "fdFamORAssem", False):
        return "protected"
    if getattr(fl, "fdAssembly", False):
        return "internal"
    return "private"


class Assembly:
    def __init__(self, path: Path):
        if dnfile is None:
            raise RuntimeError("缺少 Python 套件 dnfile（pip install dnfile）")
        self.path = Path(path)
        pe = dnfile.dnPE(str(path), fast_load=False)
        if not getattr(pe, "net", None) or not pe.net.mdtables:
            raise ValueError(f"{path} 不是 .NET 組件")
        self.md = pe.net.mdtables
        self._pe = pe
        self.name = ""
        if self.md.Assembly and self.md.Assembly.rows:
            self.name = _s(self.md.Assembly.rows[0].Name)
        self.types: list[TypeInfo] = []
        self._load()
        self.by_full = {t.full: t for t in self.types}
        self.by_simple: dict[str, list[TypeInfo]] = {}
        for t in self.types:
            self.by_simple.setdefault(t.simple, []).append(t)

    # names used inside signatures
    def type_name_of(self, tag: int, idx: int) -> str:
        try:
            if tag == 0:
                r = self.md.TypeDef.rows[idx - 1]
                return self._nested_name.get(idx, _s(r.TypeName)).split("`")[0]
            if tag == 1:
                r = self.md.TypeRef.rows[idx - 1]
                return _s(r.TypeName).split("`")[0]
            if tag == 2:
                r = self.md.TypeSpec.rows[idx - 1]
                return SigReader(_blob(r.Signature), self).type()
        except (IndexError, AttributeError):
            pass
        return "?"

    def _load(self) -> None:
        md = self.md
        enclosing: dict[int, int] = {}
        if md.NestedClass:
            for r in md.NestedClass.rows:
                enclosing[r.NestedClass.row_index] = r.EnclosingClass.row_index
        self._nested_name: dict[int, str] = {}
        self._method_owner: dict[int, tuple[int, str]] = {}
        rows = md.TypeDef.rows if md.TypeDef else []

        def full_name(i: int) -> tuple[str, str]:
            r = rows[i - 1]
            if i in enclosing:
                ns, outer = full_name(enclosing[i])
                return ns, f"{outer}/{_s(r.TypeName)}"
            return _s(r.TypeNamespace), _s(r.TypeName)

        props: dict[int, list] = {}
        if md.PropertyMap:
            for r in md.PropertyMap.rows:
                props[r.Parent.row_index] = [p.row for p in (r.PropertyList or [])]
        for i, r in enumerate(rows, 1):
            ns, name = full_name(i)
            if name == "<Module>":
                continue
            fl = r.Flags
            kind = "interface" if getattr(fl, "tdInterface", False) else "class"
            base = ""
            if r.Extends and r.Extends.row_index:
                base = self.type_name_of({"TypeDef": 0, "TypeRef": 1, "TypeSpec": 2}.get(r.Extends.table.name, 1),
                                         r.Extends.row_index)
            if base in ("ValueType",):
                kind = "struct"
            elif base == "Enum":
                kind = "enum"
            elif base == "MulticastDelegate":
                kind = "delegate"
            acc = "public" if (getattr(fl, "tdPublic", False) or getattr(fl, "tdNestedPublic", False)) else "internal"
            t = TypeInfo(ns, name, kind, "" if base in ("Object", "ValueType", "Enum") else base, acc)
            self._nested_name[i] = name.split("/")[-1]
            for fr in (r.FieldList or []):
                f = fr.row
                try:
                    sr = SigReader(_blob(f.Signature), self)
                    sr.u8()
                    ft = sr.type()
                except (IndexError, ValueError):
                    ft = "?"
                t.fields.append((_s(f.Name), ft, bool(getattr(f.Flags, "fdStatic", False)), _access_f(f.Flags)))
            for mr in (r.MethodList or []):
                m = mr.row
                self._method_owner[mr.row_index] = (i, name)
                try:
                    has_this, gen, ret, ptypes = SigReader(_blob(m.Signature), self).method_sig()
                except (IndexError, ValueError):
                    has_this, gen, ret, ptypes = True, 0, "?", []
                names = {}
                for pr in (m.ParamList or []):
                    p = pr.row
                    if p.Sequence:
                        names[p.Sequence] = _s(p.Name)
                params = [(pt, names.get(k + 1, f"arg{k}")) for k, pt in enumerate(ptypes)]
                t.methods.append(Method(_s(m.Name), params, ret, bool(getattr(m.Flags, "mdStatic", False)),
                                        _access_m(m.Flags), gen))
            for p in props.get(i, []):
                try:
                    sr = SigReader(_blob(p.Type), self)
                    sr.u8()
                    n = sr.cuint()
                    pt = sr.type()
                    if n:
                        pt += f" this[{n}]"
                except (IndexError, ValueError):
                    pt = "?"
                t.properties.append((_s(p.Name), pt))
            self.types.append(t)

    # ------------------------------------------------- harmony patches
    def user_strings(self) -> list[str]:
        """String literals in the code (#US heap)."""
        h = getattr(self._pe.net, "user_strings", None)
        data = bytes(getattr(h, "__data__", b"") or b"")
        out, i = [], 1
        while i < len(data):
            sr = SigReader(data[i:i + 5], self)
            try:
                n = sr.cuint()
            except IndexError:
                break
            if n == 0:
                i += 1
                continue
            raw = data[i + sr.i:i + sr.i + n - 1]
            out.append(raw.decode("utf-16-le", errors="replace"))
            i += sr.i + n
        return out

    def _attr_class(self, ctor) -> str:
        """Name of the attribute class a CustomAttribute row's constructor belongs to."""
        tbl = ctor.table.name if ctor.table else ""
        if tbl == "MethodDef":
            return self._method_owner.get(ctor.row_index, (0, ""))[1].split("/")[-1]
        if tbl == "MemberRef":
            cls = ctor.row.Class
            tag = {"TypeDef": 0, "TypeRef": 1, "TypeSpec": 2}.get(cls.table.name if cls.table else "", -1)
            return self.type_name_of(tag, cls.row_index) if tag >= 0 else ""
        return ""

    def _ctor_params(self, ctor) -> list[str]:
        sig = ctor.row.Signature
        try:
            return SigReader(_blob(sig), self).method_sig()[3]
        except (IndexError, ValueError, AttributeError):
            return []

    @staticmethod
    def _attr_args(blob: bytes, params: list[str]) -> list:
        """Fixed arguments of a custom attribute: strings and System.Type names as
        str, enums as int, arrays as lists. Stops at the first type it can't read."""
        if blob[:2] != b"\x01\x00":
            return []
        i, out = 2, []

        def ser() -> Optional[str]:
            nonlocal i
            if blob[i] == 0xFF:
                i += 1
                return None
            r = SigReader(blob[i:i + 5], None)
            n = r.cuint()
            v = blob[i + r.i:i + r.i + n].decode("utf-8", errors="replace")
            i += r.i + n
            return v

        def one(t: str):
            nonlocal i
            if t in ("string", "Type"):
                return ser()
            if t == "bool":
                i += 1
                return bool(blob[i - 1])
            # enums (MethodType, ArgumentType...) and int are 4 bytes
            v = int.from_bytes(blob[i:i + 4], "little", signed=True)
            i += 4
            return v

        try:
            for t in params:
                if t.endswith("[]"):
                    n = int.from_bytes(blob[i:i + 4], "little", signed=True)
                    i += 4
                    out.append([] if n < 0 else [one(t[:-2]) for _ in range(n)])
                elif t in ("string", "Type", "bool", "int") or t[:1].isupper():
                    out.append(one(t))
                else:
                    break
        except (IndexError, ValueError):
            pass
        return out

    def harmony_patches(self) -> list[dict]:
        """Game methods this mod patches with Harmony attributes:
        [{type: "Ns.Type", simple, method, patch_class}]. Patches applied from code
        (harmony.Patch(AccessTools.Method(typeof(X), "M"))) are not listed here; see
        code_patch_names()."""
        md = self.md
        if not md.CustomAttribute:
            return []
        on_type: dict[int, list[list]] = {}
        on_method: dict[int, list[list]] = {}
        for r in md.CustomAttribute.rows:
            try:
                if self._attr_class(r.Type) != "HarmonyPatch":
                    continue
                args = self._attr_args(_blob(r.Value), self._ctor_params(r.Type))
                ptbl = r.Parent.table.name if r.Parent.table else ""
            except (AttributeError, IndexError):
                continue
            if ptbl == "TypeDef":
                on_type.setdefault(r.Parent.row_index, []).append(args)
            elif ptbl == "MethodDef":
                on_method.setdefault(r.Parent.row_index, []).append(args)

        def split(arg_lists: list[list]) -> tuple[str, str]:
            t = m = ""
            for args in arg_lists:
                for a in args:
                    if isinstance(a, str) and ("." in a or "," in a or "+" in a) and not t:
                        t = a.split(",")[0].strip().replace("+", "/")
                    elif isinstance(a, str) and not m and a:
                        m = a
            return t, m

        names = {i: self._nested_name.get(i, "") for i in on_type}
        out, seen = [], set()
        classes = set(on_type) | {self._method_owner.get(mi, (0, ""))[0] for mi in on_method}
        for ci in classes:
            ct, cm = split(on_type.get(ci, []))
            meths = [mi for mi, (owner, _) in self._method_owner.items() if owner == ci and mi in on_method]
            targets = [(ct, cm)] if (ct and cm) or not meths else []
            for mi in meths:
                mt, mm = split(on_method[mi])
                targets.append((mt or ct, mm or cm))
            for t, m in targets:
                if not t:
                    continue
                key = (t, m)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"type": t, "simple": t.split(".")[-1].split("/")[-1], "method": m,
                            "patch_class": names.get(ci) or self._method_owner.get(next(iter(meths), 0), (0, ""))[1]})
        return out

    def code_patch_names(self) -> set[str]:
        """String literals that look like member names (for patches applied from
        code with AccessTools.Method(typeof(X), "Name"))."""
        import re as _re
        return {s for s in self.user_strings() if _re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{2,60}", s)}

    def type_refs(self) -> set[str]:
        md = self.md
        return {_s(r.TypeName).split("`")[0] for r in (md.TypeRef.rows if md.TypeRef else [])}

    # ----------------------------------------------------------- lookup
    def find_type(self, name: str) -> list[TypeInfo]:
        name = name.strip().replace("global::", "").split("<")[0].replace("+", "/")
        if name in self.by_full:
            return [self.by_full[name]]
        simple = name.split(".")[-1].split("/")[-1].split("`")[0]
        hits = self.by_simple.get(simple, [])
        if "." in name:
            # Ns.Outer.Inner written C#-style
            dotted = [t for t in hits if t.full.replace("/", ".") == name]
            if dotted:
                return dotted
        return list(hits)

    def similar_types(self, name: str, n: int = 5) -> list[TypeInfo]:
        simple = name.split(".")[-1]
        keys = difflib.get_close_matches(simple, list(self.by_simple), n=n, cutoff=0.7)
        out = []
        for k in keys:
            out += self.by_simple[k][:2]
        return out[:n]


def similar_members(t: TypeInfo, name: str, n: int = 5) -> list[str]:
    return difflib.get_close_matches(name, sorted(t.member_names()), n=n, cutoff=0.55)


_cache: dict[tuple, Assembly] = {}
_cache_lock = threading.Lock()


def load(path: Path) -> Optional[Assembly]:
    """Cached by path + size + mtime. None if the file is not a .NET assembly."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return None
    key = (str(p.resolve()), st.st_size, st.st_mtime)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    try:
        a = Assembly(p)
    except Exception:  # noqa: BLE001 - native dll, corrupt file, ...
        return None
    with _cache_lock:
        _cache[key] = a
    return a


def is_managed(path: Path) -> bool:
    """True if the PE file has a CLR header (data directory 14)."""
    try:
        with open(path, "rb") as f:
            d = f.read(4096)
        if d[:2] != b"MZ":
            return False
        pe = int.from_bytes(d[0x3C:0x40], "little")
        if d[pe:pe + 4] != b"PE\0\0":
            return False
        opt = pe + 24
        magic = int.from_bytes(d[opt:opt + 2], "little")
        dd = opt + (96 if magic == 0x10B else 112)
        clr = dd + 14 * 8
        return int.from_bytes(d[clr:clr + 4], "little") != 0
    except (OSError, ValueError):
        return False
