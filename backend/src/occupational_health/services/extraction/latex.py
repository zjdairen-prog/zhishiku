r"""Turn MinerU/LaTeX math fragments into readable plain text.

MinerU 4.x returns formulas as LaTeX: inline spans as ``$...$`` and display
formulas as ``$$...$$``. It also splits glyphs with spaces (``1 . 8 5``).
Raw LaTeX is unusable in three places: embeddings, keyword search and the
result list — ``$35 ^{\circ} C$`` must be searchable as ``35℃`` and
``$\mathrm{mg/m}^{3}$`` as ``mg/m³``. This module flattens the LaTeX subset
that appears in Chinese occupational-health standards; unknown commands are
dropped instead of leaking into the stored text.
"""

from __future__ import annotations

import re

_CJK_RANGE = "\u3400-\u9fff"

_SYMBOLS = {
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "Delta": "Δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "Theta": "Θ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "Lambda": "Λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "Xi": "Ξ",
    "pi": "π",
    "Pi": "Π",
    "rho": "ρ",
    "sigma": "σ",
    "Sigma": "Σ",
    "tau": "τ",
    "upsilon": "υ",
    "phi": "φ",
    "varphi": "φ",
    "Phi": "Φ",
    "chi": "χ",
    "psi": "ψ",
    "Psi": "Ψ",
    "omega": "ω",
    "Omega": "Ω",
    "varGamma": "Γ",
    "varDelta": "Δ",
    "varTheta": "Θ",
    "varLambda": "Λ",
    "varXi": "Ξ",
    "varPi": "Π",
    "varSigma": "Σ",
    "varPhi": "Φ",
    "varPsi": "Ψ",
    "varOmega": "Ω",
    "vartheta": "θ",
    "varrho": "ρ",
    "varsigma": "ς",
    "times": "×",
    "cdot": "·",
    "div": "÷",
    "pm": "±",
    "mp": "∓",
    "le": "≤",
    "leq": "≤",
    "leqslant": "≤",
    "ge": "≥",
    "geq": "≥",
    "geqslant": "≥",
    "ne": "≠",
    "neq": "≠",
    "approx": "≈",
    "equiv": "≡",
    "sim": "～",
    "propto": "∝",
    "infty": "∞",
    "sum": "∑",
    "prod": "∏",
    "int": "∫",
    "partial": "∂",
    "nabla": "∇",
    "because": "∵",
    "therefore": "∴",
    "angle": "∠",
    "perp": "⊥",
    "parallel": "∥",
    "circ": "°",
    "degree": "°",
    "prime": "′",
    "ldots": "…",
    "cdots": "…",
    "dots": "…",
    "rightarrow": "→",
    "leftarrow": "←",
    "Rightarrow": "⇒",
    "to": "→",
    "lt": "<",
    "gt": ">",
    "ell": "ℓ",
    "hbar": "ħ",
    "lg": "lg",
    "ln": "ln",
    "log": "log",
    "exp": "exp",
    "sin": "sin",
    "cos": "cos",
    "tan": "tan",
    "arcsin": "arcsin",
    "arccos": "arccos",
    "arctan": "arctan",
    "max": "max",
    "min": "min",
    "lim": "lim",
    "det": "det",
}

_SPACES = {
    "quad": " ",
    "qquad": " ",
    ",": " ",
    ";": " ",
    ":": " ",
    "!": "",
}

# 只保留内容、丢掉命令本身（字体/字号/强调，语义已在文本里）。
_WRAPPERS = {
    "mathrm",
    "mathbf",
    "mathit",
    "mathsf",
    "mathtt",
    "mathbb",
    "mathcal",
    "mathfrak",
    "boldsymbol",
    "bm",
    "text",
    "textrm",
    "textbf",
    "textit",
    "textnormal",
    "operatorname",
    "mbox",
    "hbox",
    "mathnormal",
    "displaystyle",
    "textstyle",
    "scriptstyle",
    "scriptscriptstyle",
    "tiny",
    "scriptsize",
    "footnotesize",
    "small",
    "normalsize",
    "large",
    "Large",
    "LARGE",
    "huge",
    "Huge",
    "limits",
    "nolimits",
}
_ACCENTS = {
    "bar",
    "overline",
    "underline",
    "hat",
    "widehat",
    "tilde",
    "widetilde",
    "vec",
    "dot",
    "ddot",
}
_DELIMITERS = {"left", "right", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr"}
_DROPPED = {"tag", "label", "notag", "nonumber"}
# 只有这些环境在 \begin 后还跟着列格式参数（如 {r}）。
_ENVIRONMENTS = {
    "array",
    "tabular",
    "tabularx",
    "align",
    "aligned",
    "alignat",
    "split",
    "cases",
    "matrix",
    "pmatrix",
    "bmatrix",
    "vmatrix",
}

_SUPERSCRIPTS = {
    "0": "⁰",
    "1": "¹",
    "2": "²",
    "3": "³",
    "4": "⁴",
    "5": "⁵",
    "6": "⁶",
    "7": "⁷",
    "8": "⁸",
    "9": "⁹",
    "+": "⁺",
    "-": "⁻",
    "−": "⁻",
    "(": "⁽",
    ")": "⁾",
    "n": "ⁿ",
    "i": "ⁱ",
    "°": "°",
    "′": "′",
}
_SUBSCRIPTS = {
    "0": "₀",
    "1": "₁",
    "2": "₂",
    "3": "₃",
    "4": "₄",
    "5": "₅",
    "6": "₆",
    "7": "₇",
    "8": "₈",
    "9": "₉",
    "+": "₊",
    "-": "₋",
    "−": "₋",
    "(": "₍",
    ")": "₎",
    "a": "ₐ",
    "e": "ₑ",
    "h": "ₕ",
    "i": "ᵢ",
    "j": "ⱼ",
    "k": "ₖ",
    "l": "ₗ",
    "m": "ₘ",
    "n": "ₙ",
    "o": "ₒ",
    "p": "ₚ",
    "r": "ᵣ",
    "s": "ₛ",
    "t": "ₜ",
    "u": "ᵤ",
    "v": "ᵥ",
    "x": "ₓ",
}

_MATH_MARKERS = ("\\", "$", "{")
_MATH_SPAN = re.compile(r"\${1,2}(.+?)\${1,2}", re.S)
# 切分把 "\mathrm{" 的反斜杠切掉后，命令名会以裸词形式留在下一块里。
_ORPHANED_WRAPPER = re.compile(
    r"(?<![A-Za-z\\])(?:mathrm|mathbf|mathit|mathcal|mathsf|mathtt|boldsymbol|"
    r"operatorname|mathnormal|mbox|hbox)\s*(?=[A-Za-z0-9\u3400-\u9fff{])",
)
_OPERATOR_CHARS = re.compile(r"[\s+\-=<>≤≥±×·÷∑∫/]")
# 文本层/OCR 常丢掉上标：×103 应为 ×10³，mg/m3 应为 mg/m³。
_EXPONENT = re.compile(r"×10([1-9])(?![0-9.])")
_CUBIC = re.compile(r"(?<![A-Za-z])(cm|mm|dm|km|m)3(?![0-9A-Za-z])")
_SQUARE = re.compile(r"(?<![A-Za-z])(cm|mm|dm|km|m)2(?![0-9A-Za-z])")
_EXPONENT_MAP = str.maketrans("123456789", "¹²³⁴⁵⁶⁷⁸⁹")


def normalize_units(text: str) -> str:
    """Restore superscripts lost by PDF text layers (``×103``→``10³``, ``m3``→``m³``）。"""
    if not text:
        return text
    text = _EXPONENT.sub(
        lambda match: f"×10{match.group(1).translate(_EXPONENT_MAP)}", text
    )
    text = _CUBIC.sub(lambda match: f"{match.group(1)}³", text)
    return _SQUARE.sub(lambda match: f"{match.group(1)}²", text)


class _Reader:
    """Recursive-descent reader for the LaTeX subset MinerU emits."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def convert(self) -> str:
        parts: list[str] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\\":
                parts.append(self._command())
            elif char == "{":
                # 裸花括号（MinerU 偶尔把公式拆在分组里）只保留内容。
                self.pos += 1
                parts.append(self._group_body())
            elif char == "}":
                self.pos += 1
            elif char in "_^":
                self.pos += 1
                parts.append(_script(self._argument(), superscript=char == "^"))
            elif char == "&":
                self.pos += 1
            else:
                parts.append(char)
                self.pos += 1
        return "".join(parts)

    def _skip_spaces(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def _argument(self) -> str:
        """Read one argument: ``{...}`` group, single char or command."""
        self._skip_spaces()
        if self.pos >= len(self.text):
            return ""
        if self.text[self.pos] == "{":
            self.pos += 1
            return self._group_body()
        if self.text[self.pos] == "\\":
            return self._command()
        char = self.text[self.pos]
        self.pos += 1
        return char

    def _group_body(self) -> str:
        """Read up to the matching ``}``; ``{`` has already been consumed."""
        start = self.pos
        depth = 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\\":
                self.pos += 2
                continue
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    inner = self.text[start : self.pos]
                    self.pos += 1
                    return _Reader(inner).convert()
            self.pos += 1
        # OCR 截断导致括号不配对时，宁可保留剩余内容也不要丢弃。
        return _Reader(self.text[start:]).convert()

    def _command(self) -> str:
        self.pos += 1  # 反斜杠
        if self.pos >= len(self.text):
            return ""
        char = self.text[self.pos]
        if not char.isalpha():
            self.pos += 1
            if char in "{}":
                return ""
            if char in ",;:! ":
                return " "
            if char in "%&_#$":
                return char
            if char == "\\":
                return "\n"
            return ""
        start = self.pos
        while self.pos < len(self.text) and self.text[self.pos].isalpha():
            self.pos += 1
        name = self.text[start : self.pos]
        if name in {"frac", "dfrac", "tfrac"}:
            return _fraction(self._argument(), self._argument())
        if name == "sqrt":
            return _root(self._root_index(), self._argument())
        if name in {"begin", "end"}:
            # \begin{array}{r} 的环境名和列格式只影响排版，全部丢掉。
            environment = self._argument().strip()
            if name == "begin" and environment in _ENVIRONMENTS:
                self._skip_spaces()
                if self.pos < len(self.text) and self.text[self.pos] == "{":
                    self._argument()
            return ""
        if name in _DROPPED:
            self._argument()
            return ""
        if name in _DELIMITERS:
            self._skip_spaces()
            if self.pos >= len(self.text):
                return ""
            delimiter = self.text[self.pos]
            self.pos += 1
            return "" if delimiter == "." else delimiter
        if name in _WRAPPERS or name in _ACCENTS:
            return self._argument()
        if name in _SYMBOLS:
            return _SYMBOLS[name]
        return _SPACES.get(name, "")

    def _root_index(self) -> str:
        self._skip_spaces()
        if self.pos >= len(self.text) or self.text[self.pos] != "[":
            return ""
        end = self.text.find("]", self.pos)
        if end < 0:
            return ""
        index = _Reader(self.text[self.pos + 1 : end]).convert()
        self.pos = end + 1
        return index


def _needs_group(value: str) -> bool:
    return bool(_OPERATOR_CHARS.search(value))


def _fraction(numerator: str, denominator: str) -> str:
    # 先做空格整理，否则 "4 π r²" 里的空格会被当成运算符要求加括号。
    numerator = _tidy(numerator) or "1"
    denominator = _tidy(denominator) or "1"
    # 只在分子/分母自身含运算符时加括号，避免 "293/(273+t)" 变成 "(293)/(273+t)"。
    top = f"({numerator})" if _needs_group(numerator) else numerator
    bottom = f"({denominator})" if _needs_group(denominator) else denominator
    return f"{top}/{bottom}"


def _root(index: str, body: str) -> str:
    body = _tidy(body)
    if not body:
        return ""
    symbol = "√" if not index else f"{index}√"
    if not _needs_group(body) and len(body) <= 2:
        return f"{symbol}{body}"
    return f"{symbol}({body})"


def _script(content: str, superscript: bool) -> str:
    content = _tidy(content)
    if not content:
        return ""
    table = _SUPERSCRIPTS if superscript else _SUBSCRIPTS
    converted = "".join(table.get(char, "") for char in content)
    if converted and len(converted) == len(content):
        return converted
    marker = "^" if superscript else "_"
    if len(content) == 1:
        return f"{marker}{content}"
    return f"{marker}({content})"


def _tidy(text: str) -> str:
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t\n]+", " ", text)
    # MinerU 数学识别会把每个字形拆开（"m g / m"、"1 . 8 5"），
    # 只去掉非中文之间的空格，避免破坏中英文混排的分词。
    text = re.sub(rf"(?<=[^{_CJK_RANGE}\s]) +(?=[^{_CJK_RANGE}\s])", "", text)
    text = re.sub(r"°\s*[Cc](?![A-Za-z])", "℃", text)
    text = re.sub(r"℃+", "℃", text)
    return text.strip()


def latex_to_text(value: str | None) -> str:
    """Convert one LaTeX fragment (no surrounding prose) to plain text."""
    if not value:
        return ""
    text = value.strip().replace("$$", " ").replace("$", " ")
    if not text:
        return ""
    return _tidy(_Reader(_ORPHANED_WRAPPER.sub("", text)).convert())


def normalize_inline_math(text: str) -> str:
    """Replace ``$...$`` spans in prose while leaving the prose untouched."""
    if "$" not in text and "\\" not in text and not _ORPHANED_WRAPPER.search(text):
        return text
    result = text
    # 相邻行内公式会被识别成 "$A=$$B$"，第一轮只能配到前一个，需要再扫一遍。
    for _ in range(4):
        updated = _MATH_SPAN.sub(lambda match: latex_to_text(match.group(1)), result)
        if updated == result:
            break
        result = updated
    if "\\" in result or _ORPHANED_WRAPPER.search(result):
        # $ 未配对（切分或 OCR 丢失了定界符）时，剩下的 LaTeX 命令仍需还原。
        # 必须逐行处理：整段转换会把空行压扁，破坏段落边界。
        result = "\n".join(
            latex_to_text(line)
            if "\\" in line or _ORPHANED_WRAPPER.search(line)
            else line
            for line in result.split("\n")
        )
    # 切分把公式截断在块边界时，孤立的 $ 只是噪声。
    result = result.replace("$", "")
    # 行内公式替换后常在中文标点后留下空格（"35℃、 大气压"）。
    return re.sub(r"(?<=[，。、；：])\s+(?=[\u3400-\u9fff])", "", result)


def normalize_math_text(text: str) -> str:
    """Convert math fragments in mixed text (table cells), keeping line breaks."""
    if not any(marker in text for marker in _MATH_MARKERS):
        return text
    return "\n".join(
        latex_to_text(line)
        if any(marker in line for marker in _MATH_MARKERS)
        else line
        for line in text.split("\n")
    )
