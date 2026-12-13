"""Strict TeX subset for native Word equations. Reject unknown syntax as a unit."""

import re

SYMBOLS = {
    r"\cap": "∩", r"\cup": "∪",
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\pi": "π", r"\theta": "θ",
    r"\mu": "μ", r"\sigma": "σ", r"\Delta": "Δ", r"\lambda": "λ",
    r"\times": "×", r"\cdot": "⋅", r"\pm": "±", r"\le": "≤", r"\ge": "≥",
    r"\approx": "≈", r"\infty": "∞", r"\to": "→",
}


def equation(tex):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def element(tag, *children):
        node = OxmlElement("m:" + tag)
        node.extend(children)
        return node

    if len(tex) > 2000:
        raise ValueError
    tokens = re.findall(r"\\[a-zA-Z]+|[^\s]", tex)[::-1]

    def group(depth):
        if depth > 24 or not tokens or tokens.pop() != "{":
            raise ValueError
        result = sequence(depth + 1)
        if not tokens or tokens.pop() != "}":
            raise ValueError
        return result

    def atom(depth):
        if not tokens or depth > 24:
            raise ValueError
        token = tokens.pop()
        if token == r"\frac":
            return element("f", element("num", *group(depth)), element("den", *group(depth)))
        if token == r"\sqrt":
            hidden = element("degHide")
            hidden.set(qn("m:val"), "1")
            return element("rad", element("radPr", hidden), element("deg"), element("e", *group(depth)))
        if token not in SYMBOLS and not re.fullmatch(r"[\w+\-=(),./<>:|]", token):
            raise ValueError
        if token == "_":
            raise ValueError
        text = element("t")
        text.text = SYMBOLS.get(token, token)
        return element("r", text)

    def sequence(depth):
        parts = []
        while tokens and tokens[-1] != "}":
            base = atom(depth)
            if tokens and tokens[-1] in ("^", "_"):
                kind = "sup" if tokens.pop() == "^" else "sub"
                script = group(depth) if tokens and tokens[-1] == "{" else [atom(depth + 1)]
                base = element("s" + kind.title(), element("e", base), element(kind, *script))
            parts.append(base)
        if not parts:
            raise ValueError
        return parts

    math = element("oMath", *sequence(0))
    if tokens:
        raise ValueError
    return math
