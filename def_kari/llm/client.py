"""F-14: LLMアダプター経由の呼び出し + フォールバックチェーン(4段構成)

基本設計5.4節に基づく実装。
"""

import json
import re
from pathlib import Path

import requests

from def_kari.llm.backend import DEFAULT_LLM_BACKEND, LLM_BACKENDS
from def_kari.llm.prompts import build_system_prompt
from def_kari.llm.schema import EMOTIONS, RESPONSE_SCHEMA, VALIDATOR

MAX_CHAT_HISTORY_TURNS = 10
DEFAULT_OPTIONS = {"num_predict": 512}
LIGHTWEIGHT_OPTIONS = {"num_predict": 128, "num_ctx": 1024}

_TAG_FORMAT_MAP_PATH = Path(__file__).parent.parent.parent / "data" / "t2i_tag_format_map.json"

_THINK_CLOSED_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)
_THINK_OPEN_RE = re.compile(r"<think>.*", re.DOTALL)


def _strip_thinking(raw: str) -> str:
    result = _THINK_CLOSED_RE.sub("", raw)
    # チャットテンプレートが<think>をプロンプト側に入れるモデル（Qwen3系・R1系等）は
    # 「推論…</think>本文」と開きタグ無しで返す。対になる<think>は上で除去済みなので、
    # ここに残る</think>は開きタグ無しの閉じタグで、その手前は推論（2026-11-08）。
    # ただしJSONの値の中（"dialogue": "タグ</think>って何？" 等）にある</think>は推論の
    # 終わりではないので、最初の"{"より前にあるときだけ扱う。
    close_idx = result.find("</think>")
    brace_idx = result.find("{")
    if close_idx >= 0 and (brace_idx < 0 or close_idx < brace_idx):
        result = result[close_idx + len("</think>"):]
    result = _THINK_OPEN_RE.sub("", result)
    return result.strip()


_FIELD_NAME_FIXES = {
    r'"di?a?logues?"': '"dialogue"',
    r'"emotions?"': '"emotion"',
    r'"image_prompts?"': '"image_prompt_en"',
    r'"image_prompt_en_?"': '"image_prompt_en"',
    r'"prompt"': '"image_prompt_en"',
    r'"safety_?tags?"': '"tags"',
    r'"tagss?"': '"tags"',
    r'"exicted"': '"excited"',
    r'"tenderss"': '"tender"',
    r'"tenderness"': '"tender"',
}


def _autofix(raw: str) -> str:
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    s = re.sub(r"```[\s\S]*$", "", s)
    s = _extract_json_object(s)
    s = _escape_control_chars_in_strings(s)
    s = _fix_missing_commas(s)
    s = s.replace("‘", "'").replace("’", "'")
    # 下の2つはJSONの構造（キー・値の囲み）を直す補正なので、ダブルクォート文字列の外側にだけ掛ける。
    # 以前は文字列の中にも掛けていたため、image_prompt_en の "--ar 16:9" が "--ar \"16\":9" に
    # 書き換えられ、生の改行をエスケープした時点で正しく読めていたJSONを自分で壊していた。
    # 段1・段2が全滅して段3に落ち、セリフに \n と末尾の ", がそのまま表示された（2026-11-28）。
    # シングルクォートの値を先に直すのは、その値の中（'… 16:9'）をキーの補正から守るため。
    # シングルクォートの値をダブルクォートに変換
    s = _sub_outside_strings(r":\s*'([^']*)'", r': "\1"', s)
    # クォートなしのキー名にダブルクォートを付与 (dialogue: -> "dialogue":)
    s = _sub_outside_strings(r'(?<=[{,\s])(\w+)\s*:', r'"\1":', s)
    for pattern, replacement in _FIELD_NAME_FIXES.items():
        s = re.sub(pattern, replacement, s, flags=re.IGNORECASE)
    s = re.sub(r",\s*}", "}", s)
    s = re.sub(r",\s*]", "]", s)
    return s


def _escape_control_chars_in_strings(text: str) -> str:
    """JSON文字列値内の生の改行・タブをエスケープする。"""
    result = []
    in_string = False
    esc = False
    dquote = chr(34)
    for c in text:
        if esc:
            result.append(c)
            esc = False
            continue
        if c == chr(92):
            result.append(c)
            esc = True
            continue
        if c == dquote:
            in_string = not in_string
            result.append(c)
            continue
        if in_string:
            if c == chr(10):
                result.append(chr(92) + "n")
                continue
            if c == chr(13):
                result.append(chr(92) + "r")
                continue
            if c == chr(9):
                result.append(chr(92) + "t")
                continue
        result.append(c)
    return "".join(result)


def _sub_outside_strings(pattern: str, repl: str, text: str) -> str:
    """ダブルクォート文字列（バックスラッシュのエスケープを考慮）の外側にだけ re.sub を掛ける。
    閉じていない文字列は末尾まで文字列として扱い、書き換えない。"""
    out = []
    outside_start = 0
    i = 0
    n = len(text)
    while i < n:
        if text[i] != '"':
            i += 1
            continue
        out.append(re.sub(pattern, repl, text[outside_start:i]))
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                break
            j += 1
        end = min(j + 1, n)
        out.append(text[i:end])
        i = outside_start = end
    out.append(re.sub(pattern, repl, text[outside_start:]))
    return "".join(out)


def _fix_missing_commas(text: str) -> str:
    """JSON内でカンマが欠落しているパターンを修復する。"""
    dq = chr(34)
    pattern = "(" + dq + ")\\s*\\n\\s*(" + dq + ")"
    replacement = "\\1,\\n  \\2"
    return re.sub(pattern, replacement, text)


def _extract_json_object(text: str) -> str:
    """テキストからJSON objectを抽出する。波括弧のネストを追跡し、
    最初の{から対応する}までを返す。JSON後の余計なテキストを除去する。"""
    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        c = text[i]
        if escape:
            escape = False
            continue
        if c == "\\":
            escape = True
            continue
        if c == "\"":

            in_string = not in_string
            continue
        if in_string:
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]


# _FIELD_NAME_FIXES のうちキー名の表記揺れだけを、パース済みdictのキーに直接当てるための版。
# 値の誤字（"exicted"等）は対象外（emotionの値は下の EMOTIONS 判定で扱う）。
_KEY_NAME_FIXES = [
    (re.compile(pattern.strip('"'), re.IGNORECASE), replacement.strip('"'))
    for pattern, replacement in _FIELD_NAME_FIXES.items()
    if replacement.strip('"') in RESPONSE_SCHEMA["properties"]
]


def _normalize_keys(parsed: dict) -> dict:
    """キー名の表記揺れを正規化し、スキーマ外のキーを取り除く。

    スキーマは additionalProperties: false なので、LLMが余計なキー（内心の独白
    "inner_thoughts" 等）を1つ付けただけで全段の検証に落ち、段3の正規表現が1行JSONを
    切り損ねて独白ごとセリフに混ぜてしまっていた。余計なキーは捨てて検証に進める。
    先に表記揺れ（"dialog"→"dialogue" 等）を直すのは、そうしないと本来のフィールドまで
    「スキーマ外」として捨ててしまうため。正規のキーが既にあるときは揺れ側を捨てる。
    """
    normalized = {}
    for key, value in parsed.items():
        if key in RESPONSE_SCHEMA["properties"]:
            normalized[key] = value
    for key, value in parsed.items():
        if key in RESPONSE_SCHEMA["properties"]:
            continue
        for pattern, canonical in _KEY_NAME_FIXES:
            if pattern.fullmatch(key) and canonical not in normalized:
                normalized[canonical] = value
                break
    return normalized


def _repair_types(parsed: dict) -> dict:
    """スキーマ検証前にキー名の揺れ・スキーマ外のキー・既知の型不一致を修復する。"""
    parsed = _normalize_keys(parsed)
    img = parsed.get("image_prompt_en")
    if isinstance(img, list):
        parsed["image_prompt_en"] = ", ".join(str(x) for x in img) if img else ""
    elif img is None:
        parsed["image_prompt_en"] = ""

    tags = parsed.get("tags")
    if tags is None:
        parsed["tags"] = []
    elif isinstance(tags, str):
        parsed["tags"] = [t.strip() for t in tags.split(",") if t.strip()]

    dialogue = parsed.get("dialogue")
    if dialogue is None:
        parsed["dialogue"] = ""
    elif not isinstance(dialogue, str):
        parsed["dialogue"] = str(dialogue)
    else:
        parsed["dialogue"] = _strip_dialogue_metadata(dialogue)

    emotion = parsed.get("emotion")
    if isinstance(emotion, list):
        valid = [e for e in emotion if e in EMOTIONS]
        parsed["emotion"] = valid[:2] if valid else "neutral"
    elif emotion not in EMOTIONS:
        parsed["emotion"] = "neutral"

    return parsed


def _try_parse_and_validate(text: str):
    errors = []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as e:
        return False, None, [f"JSONDecodeError: {e}"]

    if not isinstance(parsed, dict):
        return False, None, ["トップレベルがオブジェクト(dict)ではありません"]

    # セリフのキーが（表記揺れを直しても）無いJSONは、ここで成功にしない。_repair_types は
    # 無いdialogueを""で埋めるため、{"response": "…"} のような想定外のキー名だと、
    # スキーマ外のキーとして捨てられた本文の代わりに空のセリフで成功してしまう。
    # 失敗にして後段（段3・段4）へ回せば、少なくとも本文は残る（2026-11-08）。
    # ただし何も捨てていない（スキーマ内のキーだけで dialogue が無い）場合は従来どおり
    # ""で埋めて通す。失敗にすると、残っていた image_prompt_en まで失われる。
    normalized = _normalize_keys(parsed)
    if "dialogue" not in normalized and len(normalized) < len(parsed):
        return False, None, ["dialogue キーがありません（スキーマ外のキーのみ）"]

    parsed = _repair_types(parsed)

    schema_errors = list(VALIDATOR.iter_errors(parsed))
    if schema_errors:
        return False, None, [str(e.message) for e in schema_errors]
    return True, parsed, []


def _ensure_appearance_tags(parsed: dict, appearance_tags: str) -> dict:
    if not appearance_tags:
        return parsed
    existing = [t.strip() for t in parsed.get("image_prompt_en", "").split(",") if t.strip()]
    for tag in appearance_tags.split(","):
        tag = tag.strip()
        if tag and tag not in existing:
            existing.append(tag)
    parsed["image_prompt_en"] = ", ".join(existing)
    return parsed


def _append_lora_tags(parsed: dict, lora: list) -> dict:
    """LoRAのtrigger_tagsを先頭に、<lora:...>構文を末尾に付加する。"""
    if not lora:
        return parsed
    from def_kari.characters import build_lora_prompt
    lora_str = build_lora_prompt(lora)
    if not lora_str:
        return parsed
    existing = parsed.get("image_prompt_en", "")
    parsed["image_prompt_en"] = f"{existing} {lora_str}".strip() if existing else lora_str
    return parsed


def _prepend_name_tags(parsed: dict, image_name_tags: str) -> dict:
    """モデルがキャラクターを知っている場合の名前トリガーワードをプロンプト先頭に挿入する。"""
    if not image_name_tags:
        return parsed
    name_tags = [t.strip() for t in image_name_tags.split(",") if t.strip()]
    existing = [t.strip() for t in parsed.get("image_prompt_en", "").split(",") if t.strip()]
    prepend = [t for t in name_tags if t not in existing]
    if prepend:
        parsed["image_prompt_en"] = ", ".join(prepend + existing)
    return parsed


_tag_format_map_cache: dict[str, list[tuple[tuple[str, ...], str]]] | None = None


def _load_tag_format_map() -> dict[str, list[tuple[tuple[str, ...], str]]]:
    """data/t2i_tag_format_map.jsonから{danbooru: e621}の対応表を読み込み、
    danbooru→e621・e621→danbooruの双方向の照合リストに変換してキャッシュする。

    値は「1girl」→「solo, female」のように複数語(複数セグメント)になりうる
    ため、キー側もタプル化したセグメント列で持ち、_normalize_tag_format側で
    スライディングウィンドウ照合する(単純な1セグメントdictだと逆方向変換時に
    「solo, female」を1つのタグとして拾えない)。segment数の多い順に並べておき、
    より長い一致を優先させる(例: 将来「multiple girls, solo」のような3語以上の
    対応が増えても、短い部分一致に食われないように)。
    """
    global _tag_format_map_cache
    if _tag_format_map_cache is not None:
        return _tag_format_map_cache
    forward: list[tuple[tuple[str, ...], str]] = []
    backward: list[tuple[tuple[str, ...], str]] = []
    try:
        entries = json.loads(_TAG_FORMAT_MAP_PATH.read_text(encoding="utf-8"))
        for entry in entries:
            d = str(entry.get("danbooru", "")).strip().lower()
            e = str(entry.get("e621", "")).strip().lower()
            if not d or not e:
                continue
            d_segs = tuple(s.strip() for s in d.split(",") if s.strip())
            e_segs = tuple(s.strip() for s in e.split(",") if s.strip())
            if d_segs and e_segs:
                forward.append((d_segs, e.strip()))
                backward.append((e_segs, d.strip()))
    except Exception:
        pass
    forward.sort(key=lambda pair: len(pair[0]), reverse=True)
    backward.sort(key=lambda pair: len(pair[0]), reverse=True)
    _tag_format_map_cache = {"danbooru_to_e621": forward, "e621_to_danbooru": backward}
    return _tag_format_map_cache


def _apply_tag_lookup(segments: list[str], lookup: list[tuple[tuple[str, ...], str]]) -> list[str]:
    """セグメント列の先頭から順に、lookup(長い一致優先)にマッチする箇所を
    置換後の値へ差し替える。マッチしないセグメントはそのまま素通しする。"""
    lowered = [s.lower() for s in segments]
    result: list[str] = []
    i = 0
    n = len(segments)
    while i < n:
        matched = False
        for keys, replacement in lookup:
            k = len(keys)
            if k <= n - i and tuple(lowered[i:i + k]) == keys:
                result.append(replacement)
                i += k
                matched = True
                break
        if not matched:
            result.append(segments[i])
            i += 1
    return result


def _normalize_tag_format(parsed: dict, tag_format: str) -> dict:
    """image_prompt_enのタグを、要求されたtag_format(danbooru/e621)の語彙に
    寄せる。LLMは指示文のラベル(「Danbooruタグ形式で」等)だけを頼りに出力する
    ため、逆側の語彙のタグが混ざって返ってくることがある(data/t2i_tag_format_map.json
    参照、ユーザーが実際にAnimagine XL/Pony Diffusion XLで検証した対応表)。

    tag_formatがdanbooru/e621以外(natural/other、自然文が期待される)の場合は
    対象外——タグ単位の語彙変換という発想自体がそぐわないため。
    完全な網羅は狙わず、既知の対応がある語だけをその場で置換する
    (未知のタグはそのまま素通し。TODO.md「T2I tag_format変換精度向上」参照)。
    """
    if tag_format not in ("danbooru", "e621"):
        return parsed
    prompt = parsed.get("image_prompt_en", "")
    if not prompt:
        return parsed
    tag_map = _load_tag_format_map()
    lookup = tag_map["e621_to_danbooru"] if tag_format == "danbooru" else tag_map["danbooru_to_e621"]
    if not lookup:
        return parsed
    segments = [t.strip() for t in prompt.split(",") if t.strip()]
    converted = _apply_tag_lookup(segments, lookup)
    parsed["image_prompt_en"] = ", ".join(converted)
    return parsed


def _call_llm(
    user_text: str,
    history: list[dict] | None = None,
    extra_instruction: str = "",
    lightweight: bool = False,
    model: str = "",
    character: dict | None = None,
    backend: str = DEFAULT_LLM_BACKEND,
    quirks: dict | None = None,
    allowed_sexual: list[str] | None = None,
    allowed_violence: list[str] | None = None,
    current_emotion: str = "",
    session_context: str = "",
    tag_format: str = "danbooru",
) -> str:
    character = character or {}
    persona = character.get("persona_description", "You are a helpful assistant.")
    appearance = character.get("appearance_tags", "")
    relationships = character.get("relationships") or {}
    try:
        from def_kari.settings import load_settings
        _user_lang = load_settings().get("user_language", "ja") or "ja"
    except Exception:
        _user_lang = "ja"
    _emotion_str = (
        ", ".join(current_emotion) if isinstance(current_emotion, list) else current_emotion
    )
    system_prompt = build_system_prompt(
        persona, appearance, quirks=quirks, user_language=_user_lang,
        allowed_sexual=allowed_sexual, allowed_violence=allowed_violence,
        content_policy=character.get("content_policy", {}),
        character_name=character.get("name", ""),
        relationships=relationships or None,
        current_emotion=_emotion_str,
        session_context=session_context,
        tag_format=tag_format,
    )

    messages: list[dict] = [{"role": "system", "content": system_prompt}]

    if history:
        for turn in history[-MAX_CHAT_HISTORY_TURNS:]:
            if "role" in turn:
                # session形式（OpenAI-style）: メッセージをそのまま追加
                messages.append({"role": turn["role"], "content": turn.get("content", "")})
            else:
                # chat形式（DEFペア形式）: user + assistant ペアに展開
                messages.append({"role": "user", "content": turn.get("user_text", "")})
                messages.append({"role": "assistant", "content": turn.get("dialogue", "")})

    if extra_instruction:
        messages.append({"role": "system", "content": extra_instruction})

    messages.append({"role": "user", "content": user_text})

    # response_format 非対応モデル向け: 最後にJSON形式をリマインドする（json_capable なモデルのみ）
    _json_capable = (quirks or {}).get("json_capable", True)
    if _json_capable:
        from def_kari.llm.prompts import _TAG_FORMAT_DESC
        _fmt = _TAG_FORMAT_DESC.get(tag_format, _TAG_FORMAT_DESC["danbooru"])
        _is_ja_lang = _user_lang == "ja"
        if _is_ja_lang:
            messages.append({"role": "system", "content":
                "必ず以下のJSON形式のみで返答すること（JSONオブジェクト以外のテキストは出力不可）:\n"
                "{\"dialogue\": \"セリフ\", \"emotion\": \"感情名\", "
                f"\"image_prompt_en\": \"{_fmt['ja']}で\", \"tags\": []}}"
            })
        else:
            messages.append({"role": "system", "content":
                "IMPORTANT: Output ONLY a JSON object (no other text):\n"
                "{\"dialogue\": \"reply\", \"emotion\": \"emotion_name\", "
                f"\"image_prompt_en\": \"{_fmt['en']}\", \"tags\": []}}"
            })

    if lightweight:
        options = LIGHTWEIGHT_OPTIONS
    else:
        from def_kari.models.registry import get_llm_profile
        _resolved_model = model
        if not _resolved_model and backend in ("textgen_webui", "llamacpp"):
            try:
                if backend == "textgen_webui":
                    from def_kari.llm.adapters import tgw as _tgw
                    _resolved_model = _tgw.get_current_model()
                else:
                    from def_kari.llm.adapters import llamacpp as _llamacpp
                    _resolved_model = _llamacpp.get_current_model()
            except Exception:
                pass
        _profile = get_llm_profile(_resolved_model)
        _mt = _profile.get("max_tokens", 512)
        _gen_params = _profile.get("generation_params", {})
        print(f"[LLM] model={model!r}, profile_max_tokens={_mt}, gen_params={_gen_params}")
        options = {"num_predict": _mt}
        options.update(_gen_params)
    chat_fn = LLM_BACKENDS[backend]["chat"]
    return chat_fn(messages, model, json_mode=True, options=options)


def generate_structured_reply(
    user_text: str,
    history: list[dict] | None = None,
    lightweight: bool = False,
    model: str = "",
    character: dict | None = None,
    backend: str = DEFAULT_LLM_BACKEND,
    quirks: dict | None = None,
    extra_instruction: str = "",
    allowed_sexual: list[str] | None = None,
    allowed_violence: list[str] | None = None,
    current_emotion: str = "",
    session_context: str = "",
    tag_format: str = "danbooru",
) -> dict:
    """F-14のフォールバックチェーン(4段構成)を実行し、最終結果と各段階のログを返す。"""
    character = character or {}
    appearance_tags = character.get("appearance_tags", "")
    image_name_tags = character.get("image_name_tags", "")
    lora = character.get("lora", [])
    quirks = quirks or {}
    attempts = []

    try:
        raw = _call_llm(
            user_text,
            history=history,
            extra_instruction=extra_instruction,
            lightweight=lightweight,
            model=model,
            character=character,
            backend=backend,
            quirks=quirks,
            allowed_sexual=allowed_sexual,
            allowed_violence=allowed_violence,
            current_emotion=current_emotion,
            session_context=session_context,
            tag_format=tag_format,
        )
    except (requests.RequestException, RuntimeError) as exc:
        attempts.append({"stage": "LLMリクエスト", "raw": "", "errors": [f"{type(exc).__name__}: {exc}"]})
        return {"success": False, "result": None, "attempts": attempts}
    if not raw:
        attempts.append({"stage": "LLMリクエスト", "raw": "", "errors": ["APIから空のレスポンスが返されました（レート制限・安全フィルターの可能性）"]})
        return {"success": False, "result": None, "attempts": attempts}
    # 思考過程（<think>…）を除いた本文。閉じていない<think>の中にJSONを書くモデルもあるため、
    # 本文が空ならJSONを拾う段（直接・段1・段2）だけは元の文字列で試す。
    # 段3・段4は本文（reply_text）だけを使う。元の文字列を使うと、トークン切れで思考だけ
    # 返ったときに推論の中身がそのままセリフとして表示されてしまう。
    # 代償として、思考の途中に書かれた「下書きの」JSONが段1・2で採用されることはあり得る。
    # 思考だけで終わった応答を空振りにするより、その下書きを使う方を意図して選んでいる。
    reply_text = _strip_thinking(raw)
    raw = reply_text or raw
    ok, parsed, errors = _try_parse_and_validate(raw)
    attempts.append({"stage": "LLMリクエスト", "raw": raw, "errors": errors})
    if ok:
        return {"success": True, "result": _append_lora_tags(_prepend_name_tags(_normalize_tag_format(_ensure_appearance_tags(parsed, appearance_tags), tag_format), image_name_tags), lora), "attempts": attempts}

    # 段1: 自動補正後の再パース
    fixed = _autofix(raw)
    ok, parsed, errors = _try_parse_and_validate(fixed)
    attempts.append({"stage": "段1. 自動補正後の再パース", "raw": fixed, "errors": errors})
    if ok:
        return {"success": True, "result": _append_lora_tags(_prepend_name_tags(_normalize_tag_format(_ensure_appearance_tags(parsed, appearance_tags), tag_format), image_name_tags), lora), "attempts": attempts}

    # 段2: 補正パターン変更による再パース
    fallback_extract = re.sub(r"^[^{]*", "", raw, count=1)
    fallback_extract = re.sub(r"[^}]*$", "", fallback_extract[::-1], count=1)[::-1]
    fallback_extract = _autofix(fallback_extract)
    ok, parsed, errors = _try_parse_and_validate(fallback_extract)
    attempts.append({"stage": "段2. 補正パターン変更による再パース", "raw": fallback_extract, "errors": errors})
    if ok:
        return {"success": True, "result": _append_lora_tags(_prepend_name_tags(_normalize_tag_format(_ensure_appearance_tags(parsed, appearance_tags), tag_format), image_name_tags), lora), "attempts": attempts}

    if not reply_text:
        # 最後の<think>が閉じていなければ、思考の途中で切れている
        # （<think>a</think><think>b… のように2つ目が切れた場合も含む）
        if raw.rfind("<think>") > raw.rfind("</think>"):
            reason = "思考過程の途中で応答が終わっています（トークン切れの可能性）"
        elif "</think>" in raw:
            reason = "思考過程のみで応答本文がありません"
        else:
            reason = "応答本文が空です"
        attempts.append({"stage": "思考過程の除去", "raw": raw, "errors": [reason]})
        return {"success": False, "result": None, "attempts": attempts}
    raw = reply_text

    # 段3: プレーンテキスト形式からの抽出
    plain_result = _try_parse_plain_format(raw)
    if plain_result:
        ok, parsed, errors = plain_result
        attempts.append({"stage": "段3. プレーンテキスト形式からの抽出", "raw": raw, "errors": errors})
        if ok:
            return {"success": True, "result": _append_lora_tags(_prepend_name_tags(_normalize_tag_format(_ensure_appearance_tags(parsed, appearance_tags), tag_format), image_name_tags), lora), "attempts": attempts}
    else:
        attempts.append({"stage": "段3. プレーンテキスト形式からの抽出", "raw": raw, "errors": ["プレーンテキスト形式に該当せず"]})

    # 段4: 生テキストをdialogueとして使用(最終安全網)
    final_raw = raw.strip()
    if final_raw:
        dialogue = _extract_dialogue(final_raw)
        emotion = "neutral"
        if quirks.get("emotion_in_text"):
            emotion = _estimate_emotion(dialogue)
        parsed = {"dialogue": dialogue, "emotion": emotion, "image_prompt_en": "", "tags": []}
        attempts.append({"stage": "段4. 生テキストをdialogueとして使用(最終安全網)", "raw": final_raw, "errors": []})
        return {"success": True, "result": _append_lora_tags(_prepend_name_tags(_normalize_tag_format(_ensure_appearance_tags(parsed, appearance_tags), tag_format), image_name_tags), lora), "attempts": attempts}

    return {"success": False, "result": None, "attempts": attempts}


_EMOTION_PATTERNS = {
    "happy": re.compile(r"嬉し|楽し|♪|えへ|わくわく|にこ|笑|ふふ|やった|幸せ|喜", re.IGNORECASE),
    "angry": re.compile(r"怒|むか|ふざけ|許さ|うるさ|黙れ|馬鹿|くそ|腹が立", re.IGNORECASE),
    "sad": re.compile(r"悲し|寂し|泣|つら|切な|ごめん|残念|しくしく|うう", re.IGNORECASE),
    "surprised": re.compile(r"驚|えっ|まさか|びっくり|うそ|ええ|信じられ", re.IGNORECASE),
    "scared": re.compile(r"怖|恐|こわ|ひぃ|震え|おびえ|不安|やめて", re.IGNORECASE),
    "disgusted": re.compile(r"気持ち悪|嫌[だい]|ゲッ|うげ|最悪|汚|不快", re.IGNORECASE),
    "excited": re.compile(r"すごい|最高|やばい|テンション|燃え|熱い|興奮|いける", re.IGNORECASE),
    "tender": re.compile(r"愛し|大切|好き[だよ]|守り|優し|ぎゅ|抱き|温か", re.IGNORECASE),
    "thoughtful": re.compile(r"考え|思う|なるほど|そうか|むむ|確かに|興味深", re.IGNORECASE),
    "embarrassed": re.compile(r"恥ずかし|照れ|赤面|もう|やだ|見ないで|ばか", re.IGNORECASE),
    "tired": re.compile(r"疲れ|眠い|だるい|ふぁ|くたくた|もう無理|休み", re.IGNORECASE),
}


def _estimate_emotion(text: str) -> str:
    """テキストから感情を推定する。複数マッチ時は最初にマッチしたものを採用。"""
    for emotion, pattern in _EMOTION_PATTERNS.items():
        if pattern.search(text):
            return emotion
    return "neutral"


_DIALOGUE_FIELD_RE = re.compile(
    r'["\']?dialogues?["\']?\s*:\s*["\']?((?:[^"\'\\}]|\\.)*)(?:["\']|$)',
    re.DOTALL,
)

_META_START_RE = re.compile(
    r"^[\s]*(?:emotion|image_prompt|tags|description|dialogue\s*\||"
    r"character'?s?\s*emotion|response:|safety|nsfw|violence|"
    r"image_url|translation|instruction|note|context|system|"
    r"warning|disclaimer|"
    r"self[- ]?correct|check(?:ed|list)?\.?|✅|→\s*Checked|"
    r"output\s*(?:generation|format)|JSON\s*(?:structure|keys?)|"
    r"http[s]?://|```|---|#{2,})",
    re.IGNORECASE | re.MULTILINE,
)


def _extract_dialogue(raw: str) -> str:
    """生テキストからセリフ部分のみを抽出する。

    1. JSON風テキストに"dialogue"フィールドがあれば正規表現で値を抽出
    2. 「」で囲まれたセリフがあればそれを連結
    3. メタ情報の開始位置でカットし、最初の段落を使う
    """
    dialogue_match = _DIALOGUE_FIELD_RE.search(raw)
    if dialogue_match:
        val = dialogue_match.group(1)
        val = val.replace("\\n", "\n").replace('\\"', '"')
        return val.strip()

    clean = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    clean = re.sub(r"```[\s\S]*$", "", clean)
    clean = re.sub(r"^\{[\s]*", "", clean)

    meta_match = _META_START_RE.search(clean)
    text = clean[:meta_match.start()].strip() if meta_match else clean.strip()

    from def_kari.config import MIN_QUOTED_DIALOGUE_LEN
    quoted = re.findall(r"「([^」]+)」", text)
    if quoted:
        joined = "".join(quoted)
        if len(joined) > MIN_QUOTED_DIALOGUE_LEN:
            return joined

    lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            if lines:
                break
            continue
        lines.append(stripped)

    result = "\n".join(lines) if lines else raw.strip().split("\n")[0]
    # モデルが出力全体をJSON文字列リテラルとして包んだ場合（例: "\"content\""）を剥がす
    if result.startswith('\\"') and result.endswith('\\"'):
        result = result[2:-2].replace("\\n", "\n").replace('\\"', '"')
    elif result.startswith('"') and result.endswith('"') and len(result) > 2:
        result = result[1:-1].replace("\\n", "\n").replace('\\"', '"')

    # 繰り返しループ検出: 同一文字/単語が大量に続く出力を空として返す
    if len(result) > 200:
        _sample = result[:400]
        _unique_ratio = len(set(_sample)) / len(_sample)
        if _unique_ratio < 0.05:
            return ""
        # 短いトークンが50回以上連続する場合も破棄
        _rep = re.search(r'(.{1,20}?)\1{50,}', result)
        if _rep:
            return ""

    return result


_METADATA_IN_DIALOGUE_RE = re.compile(
    # *[image_prompt_en: ...]*  / *[tags: [...]]*  (内側の[]を許容)
    r'\*?\s*\[(?:image_prompt_en|image_prompt|tags|emotions?)(?:[^\[\]]|\[[^\]]*\])*\]\*?'
    r'|\*image_prompt_en\s*:[^\*]+\*'                               # *image_prompt_en: ...*
    r'|\*\s*\[[^\]぀-鿿]*\]\s*\*'                          # *["word", "word"]* など日本語なし括弧
    r'|\n\s*---+\s*(?:\n|$)',                                       # --- 区切り線
    re.IGNORECASE | re.MULTILINE,
)


def _strip_dialogue_metadata(dialogue: str) -> str:
    """dialogue フィールドに混入したメタデータ行を除去する。"""
    result = _METADATA_IN_DIALOGUE_RE.sub("", dialogue)
    return result.strip()


_PLAIN_IMAGE_PROMPT_RE = re.compile(r"image_prompt_en\s*[:=]\s*(.+)", re.IGNORECASE)
_PLAIN_TAGS_RE = re.compile(r"tags\s*[:=]\s*\[([^\]]*)\]", re.IGNORECASE)


_PLAIN_DIALOGUE_FIELD_RE = re.compile(
    r'["\']?dialogues?["\']?\s*:\s*["\']?(.*?)(?=\s*\n\s*["\']?(?:emotion|image_prompt|tags|safety_tags)["\']?\s*:|\Z)',
    re.DOTALL | re.IGNORECASE,
)
_PLAIN_EMOTION_FIELD_RE = re.compile(
    r'["\']?emotions?["\']?\s*:\s*["\']?([\w_]+)["\']?',
    re.IGNORECASE,
)


def _try_parse_plain_format(raw: str):
    m_img = _PLAIN_IMAGE_PROMPT_RE.search(raw)
    m_dlg = _PLAIN_DIALOGUE_FIELD_RE.search(raw)
    if not m_img and "<|im_end|>" not in raw and not m_dlg:
        return None

    if m_dlg:
        dialogue = m_dlg.group(1).strip()
        if raw[m_dlg.start(1) - 1:m_dlg.start(1)] == '"':
            # JSONの文字列として書かれた値（段1・2で読めなかったJSONの残骸）。区切りのカンマと
            # エスケープを外さないと、末尾の ", や \n がそのままセリフに出る。
            dialogue = dialogue.rstrip(",").rstrip()
            dialogue = dialogue[:-1] if dialogue.endswith('"') else dialogue
            dialogue = dialogue.replace("\\n", "\n").replace('\\"', '"').strip()
        else:
            dialogue = dialogue.strip('"').strip("'")
    elif "<|im_end|>" in raw:
        dialogue = raw.split("<|im_end|>")[0].strip()
    else:
        dialogue = raw.strip()
    image_prompt_en = m_img.group(1).strip().strip('"').strip("'") if m_img else ""
    m_emo = _PLAIN_EMOTION_FIELD_RE.search(raw)
    emotion = m_emo.group(1).strip() if m_emo else "neutral"

    tags = []
    m_tags = _PLAIN_TAGS_RE.search(raw)
    if m_tags:
        tags = [t.strip().strip('"').strip("'") for t in m_tags.group(1).split(",") if t.strip()]

    parsed = {
        "dialogue": dialogue,
        "emotion": emotion,
        "image_prompt_en": image_prompt_en,
        "tags": tags,
    }
    # 他の段と同じ補正・検証を通す（以前は "cheerful" 等の感情がそのまま通っていた）
    parsed = _repair_types(parsed)
    schema_errors = [str(e.message) for e in VALIDATOR.iter_errors(parsed)]
    if schema_errors:
        return False, None, schema_errors
    return True, parsed, []
