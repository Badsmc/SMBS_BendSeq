"""Shared SMBS interface language and source-string translation catalog."""

import locale
from functools import lru_cache
from freecad.bendseq.paths import TRANSLATIONS
import json
import re
from string import Formatter


@lru_cache(maxsize=16)
def _catalog(language):
    path = TRANSLATIONS / language / "catalog.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise ValueError(f"Invalid translation catalog: {path}")
    return data


@lru_cache(maxsize=2)
def _source_keys(language):
    """Build the reverse index only when this source language is needed."""
    keys = {}
    for key, message in _catalog(language).items():
        keys.setdefault(message, key)
    return keys


def _translation_key(source):
    if source in _catalog("en"):
        return source
    key = _source_keys("en").get(source)
    if key is not None:
        return key
    return _source_keys("ru").get(source, source)


@lru_cache(maxsize=16)
def language_metadata(language):
    path = TRANSLATIONS / language / "metadata.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


_LANGUAGE_CODES = {
    "en": "en", "english": "en",
    "ru": "ru", "russian": "ru",
    "de": "de", "german": "de", "deutsch": "de",
    "fr": "fr", "french": "fr", "français": "fr",
    "es": "es", "spanish": "es", "español": "es",
    "it": "it", "italian": "it", "italiano": "it",
    "pt": "pt", "portuguese": "pt", "português": "pt",
    "pl": "pl", "polish": "pl", "polski": "pl",
    "cs": "cs", "czech": "cs", "čeština": "cs",
    "nl": "nl", "dutch": "nl", "nederlands": "nl",
    "zh": "zh", "chinese": "zh", "中文": "zh",
    "ja": "ja", "japanese": "ja", "日本語": "ja",
    "ko": "ko", "korean": "ko", "한국어": "ko",
}
_SUPPORTED = tuple(dict.fromkeys(_LANGUAGE_CODES.values()))
_SYSTEM = ("", "system", "system default", "auto", "default")


def resolve_language(freecad_language="", system_language="en"):
    language = freecad_language.strip().casefold()
    if language in _SYSTEM:
        language = system_language.strip().casefold()
    token = language.replace("-", "_").replace(" ", "_").split("_", 1)[0]
    resolved = _LANGUAGE_CODES.get(token)
    if resolved:
        return resolved
    for code in _SUPPORTED:
        if any(token == name.casefold() for name in language_metadata(code).get("locale_names", ())):
            return code
    return "en"


def interface_language():
    try:
        import FreeCAD as App
    except ImportError:
        return "en"
    general = App.ParamGet("User parameter:BaseApp/Preferences/General")
    preference = general.GetString("Language", "")
    if preference.strip().casefold() not in _SYSTEM:
        return resolve_language(preference)
    try:
        from PySide import QtCore
    except ImportError:
        QtCore = None
    system_language = QtCore.QLocale().name() if QtCore is not None else (locale.getlocale()[0] or "en")
    return resolve_language(preference, system_language)


def tr(source, /, *, language=None, **values):
    language = interface_language() if language is None else language
    key = _translation_key(source)
    english = _catalog("en").get(key, source)
    # The JSON catalogs are the authoritative translations of Python UI
    # strings. The native QM resource also serves Designer forms; it must
    # not override more recent JSON entries with stale translations.
    source = _catalog(language).get(key, english)
    if values:
        diagnostic_fields = {"error", "reason", "details", "detail", "warning", "message", "text"}
        values = {
            key: tr_message(value, language=language)
            if key in diagnostic_fields and isinstance(value, (str, Exception)) else value
            for key, value in values.items()
        }
    return source.format(**values) if values else source


@lru_cache(maxsize=4)
def _message_patterns(source_language, target_language):
    """Match already formatted diagnostics from the headless core."""
    patterns = []
    formatter = Formatter()
    for key, source in _catalog(source_language).items():
        translated = _catalog(target_language).get(key, source)
        if "{" not in source or source == translated:
            continue
        try:
            chunks = list(formatter.parse(source))
        except ValueError:
            continue
        literal_length = sum(len(literal) for literal, _, _, _ in chunks)
        if literal_length < 12:
            continue
        expression = "^" + "".join(
            re.escape(literal) + ("(.+?)" if field is not None else "")
            for literal, field, _, _ in chunks
        ) + "$"
        patterns.append((literal_length, re.compile(expression, re.DOTALL), chunks, translated))
    return tuple(sorted(patterns, key=lambda item: item[0], reverse=True))


@lru_cache(maxsize=16)
def _diagnostic_catalog(language):
    """Supplemental core diagnostics are lazy; ordinary UI strings stay small."""
    path = TRANSLATIONS / language / "diagnostics.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not all(isinstance(k,str) and isinstance(v,str) for k,v in data.items()):
        raise ValueError(f"Invalid translation catalog: {path}")
    return data


@lru_cache(maxsize=4)
def _diagnostic_index(language):
    exact, buckets = {}, {}
    target = _diagnostic_catalog(language)
    for key, source in _diagnostic_catalog("en").items():
        translated = target.get(key, source)
        if translated == source:
            continue
        chunks = tuple(Formatter().parse(source))
        literal_length = sum(len(literal) for literal,_,_,_ in chunks)
        if not any(field is not None for _,field,_,_ in chunks):
            exact[source] = translated
        elif literal_length >= 12:
            expression = "^" + "".join(re.escape(literal) + ("(.+?)" if field is not None else "")
                                     for literal,field,_,_ in chunks) + "$"
            # Avoid scanning every extra regex during animation/status changes.
            prefix = chunks[0][0]
            bucket = prefix[:3] if len(prefix)>=3 else ""
            buckets.setdefault(bucket, []).append((literal_length,re.compile(expression,re.DOTALL),chunks,translated))
    for patterns in buckets.values():
        patterns.sort(key=lambda item:item[0], reverse=True)
    return exact, buckets


def _render_message(value, patterns, language, depth):
    for _, pattern, chunks, translated in patterns:
        match = pattern.fullmatch(value)
        if match is None:
            continue
        captured = iter(match.groups())
        by_name = {}
        positions = []
        for _, field, _, _ in chunks:
            if field is not None:
                part = next(captured)
                positions.append(part)
                if field and not field.isdigit():
                    by_name[field] = part
        index = 0
        output = []
        for literal, field, _, _ in Formatter().parse(translated):
            output.append(literal)
            if field is not None:
                if field and not field.isdigit():
                    part = by_name[field]
                    if (depth < 3 and part != value and
                            field in {"error","reason","details","detail","warning","message","text"}):
                        part = tr_message(part, language=language, _depth=depth+1)
                    output.append(part)
                elif field:
                    output.append(positions[int(field)])
                else:
                    output.append(positions[index])
                    index += 1
        return "".join(output)
    return None


def tr_message(message, *, language=None, _depth=0):
    """Translate a formatted core error at the UI boundary, retaining its data."""
    value = str(message)
    if not value:
        return value
    language = interface_language() if language is None else language
    if language not in _SUPPORTED:
        language = "en"
    # Internal verdict identifiers are stable. Translate their known display
    # meanings without changing raw machine reports or third-party exceptions.
    reason_keys = {
        "TIME_BUDGET":"auto_tooling_timeout", "UNASSIGNED_TOOLING":"select_a_punch_and_die_first",
        "FIRST_CONFIRMED_COLLISION":"collision", "UNVERIFIED":"unverified_5f496335",
        "NOT_EVALUATED":"not_run",
    }
    if value in reason_keys:
        return tr(reason_keys[value],language=language)
    if _depth < 3:
        match=re.fullmatch(r"((?:ValueError|RuntimeError|KeyError|TypeError|OSError|[A-Za-z]+Error): )(.+)",value,re.DOTALL)
        if match:
            translated=tr_message(match[2],language=language,_depth=_depth+1)
            return match[1]+translated
    if value.startswith("UNVERIFIED: "):
        prefix = "UNVERIFIED" if language == "en" else tr("unverified_5f496335", language=language)
        return prefix + ": " + tr_message(value[len("UNVERIFIED: "):], language=language, _depth=_depth+1)
    exact = _catalog(language).get(_translation_key(value))
    if exact is not None:
        return exact
    sources = ("ru",) if language == "en" else (("en",) if language == "ru" else ("en", "ru"))
    patterns = (item for source in sources for item in _message_patterns(source, language))
    result = _render_message(value, patterns, language, _depth)
    if result is not None:
        return result
    if language != "en":
        exact,buckets = _diagnostic_index(language)
        if value in exact:
            return exact[value]
        patterns = tuple(buckets.get(value[:3], ())) + tuple(buckets.get("", ()))
        if patterns:
            result = _render_message(value, patterns, language, _depth)
            if result is not None:
                return result
    return value


_PHASE_LABELS = {
    "APPROACH": "pdf_approach", "CONTACT": "pdf_contact", "BENDING": "bend",
    "FORMING": "bend", "BOTTOM": "pdf_bottom", "RETRACT": "pdf_retract",
    "IDLE": "waiting", "LOAD_TO_GAUGE": "phase_gauge", "STEP_COMPLETE": "phase_done",
    "TRANSFER": "phase_transfer", "COMPLETED": "completed", "PLAYING": "running",
    "PAUSED": "pause", "BEND_ONLY": "bend_only", "FULL_CYCLE": "full_cycle",
    "RETURN": "pdf_retract", "SETUP": "pdf_setup",
}


def phase_label(phase):
    """Preserve unknown phase IDs and translate known ones only for display."""
    key = _PHASE_LABELS.get(str(phase).upper())
    return tr(key) if key else str(phase)


# Grammar tokens are stable API/file identifiers; localize the explanation
# around them, not the identifiers themselves.
_BCODE_FIELDS = frozenset(("STATION CLAMPS SEGMENTS REVERSE TOOL_REFS HEADER THICKNESS "
    "KFACTOR BACKGAUGE CYCLE OPTIONS BEND STAGE ANGLE ROTATE TOOL TOOL_LENGTH "
    "SETUP_SAMPLE GAUGE_SAMPLE GEOMETRY MACHINE END_PROGRAM END_BEND "
    "X R Z1 Z2 X1 X2 Y1 Y2 FORCE SPEED DWELL CROWNING FLIP").split())
_BCODE_FIELD_GROUPS = frozenset(("UNITS MM · B-CODE 1.0", "BACKGAUGE / STATION",
    "CLAMPS / CYCLE", "OPTIONS · operation_weights", "SEGMENTS · side",
    "CLAMPS · count", "BEND · axes", "B-Code · GEOMETRY", "B-Code · BEND"))
_BCODE_ALIASES = {"B-Code > 4 MiB": "bcode_program_limit",
    "B-Code · busy": "bcode_busy_message",
    "B-Code · timeline": "bcode_timeline_mismatch",
    "Invalid number": "bcode_invalid_number"}


def bcode_error_text(message, *, language=None):
    """Explain malformed offline B-Code without translating its syntax."""
    value = str(message)
    key = _BCODE_ALIASES.get(value)
    if key:
        return tr(key, language=language)
    if value in _BCODE_FIELDS or value in _BCODE_FIELD_GROUPS:
        return tr("bcode_invalid_field", language=language, field=value)
    match = re.fullmatch(r"#(\d+) · (\S+)", value)
    if match:
        return tr("bcode_invalid_line", language=language, line=match[1], field=match[2])
    if " · " in value:
        operation, field = value.rsplit(" · ", 1)
        if field in _BCODE_FIELDS and operation:
            return tr("bcode_invalid_operation_field", language=language, operation=operation, field=field)
    return tr_message(value, language=language)


def stage_label(stage, *, language=None):
    key = {"SINGLE":"bend", "PREBEND":"prebend", "FINISH":"finish_bend"}.get(str(stage))
    return tr(key, language=language) if key else str(stage)


def evidence_label(status, *, language=None):
    """Display evidence in the selected language without strengthening it."""
    if str(status) == "COARSE_3D_CONDITIONAL_END_ZONE":
        return tr("conditional",language=language) + " · " + tr("unverified_5f496335",language=language)
    key = {
        "COLLISION":"collision", "CONDITIONAL":"conditional",
        "UNVERIFIED":"unverified_5f496335", "NOT_EVALUATED":"not_run",
        "SAMPLED_CLEAR":"sampled_clear_short", "SAMPLED_3D_CLEAR_NOT_CONTINUOUS":"sampled_clear_short",
        "SECTION_CLEAR_3D_UNVERIFIED":"diagnostic_section_clear_3d_unverified",
        "COARSE_3D_NO_PROVEN_COLLISION":"diagnostic_coarse_clear_unverified",
    }.get(str(status))
    return tr(key, language=language) if key else str(status)


def component_label(component, *, language=None):
    """Keep actual panel/bend IDs, translate only known physical components."""
    text = str(component) if component is not None else ""
    key = {"DIE":"die", "PUNCH":"punch", "CLAMPS":"clamps", "CLAMP":"clamps"}.get(text.upper())
    return tr(key, language=language) if key else text
