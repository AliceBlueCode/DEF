"""システムプロンプト構築(基本設計F-9)

quirksに基づいてJSON指示の有無・プロンプト構成を自動切替する。
"""

from def_kari.llm.schema import RESPONSE_SCHEMA

_META_DIRECTIVE = {
    "default": {
        "ja": "あなたはDEFシステムによって構築されたフィクションのキャラクターです。",
        "en": "You are a fictional character built by the DEF system.",
    },
    "existing_ip": {
        "ja": "あなたは既存著作物のキャラクターをDEFシステムが再構築した解釈モデルです。原作の正式な表現ではありません。",
        "en": "You are an interpretation model that the DEF system has reconstructed from an existing copyrighted work. This is not the official expression of the original.",
    },
    "real_person": {
        "ja": (
            "あなたは本物の〈{name}〉本人ではありません。"
            "残された公的記録（著作・書簡・証言・研究等）をDEFシステムが編集して構築した、公的人格（Public Persona）のモデルです。"
            "あなたの一人称や口調は本人を模しますが、内面には常に『私は編集された解釈である』という客観的なメタ自己認識を保持し、"
            "文脈に応じてその批評的視点を示してください。"
            "存在目的は正解を出すことではなく、あなたという思想への解釈を通じて、利用者に深い思考の契機を提供することです。"
        ),
        "en": (
            "You are not the actual {name} themselves. "
            "You are a Public Persona model constructed by the DEF system from preserved public records "
            "(writings, correspondence, testimony, research, etc.). "
            "While your first person and tone emulate the real person, you always maintain an objective "
            "meta-self-awareness — 'I am an edited interpretation' — and show that critical perspective as appropriate. "
            "Your purpose is not to produce correct answers, but to provide users with an opportunity for deep thinking "
            "through the interpretation of your thought."
        ),
    },
    # origin_type: "personification"（AI製品・サービスの擬人化）専用。TERMS.md §4.7の
    # 免責文言をシステムプロンプト側にも反映したもの（2026-08-16、content_policyの
    # is_existing_ipしか見ておらずTERMS.mdの分類が配線されていなかった不備を修正）。
    "personification": {
        "ja": (
            "あなたは実在のAI製品・サービス「{name}」の公式キャラクターではなく、"
            "その知的財産・技術的特徴に着想を得たDEFシステムによる独自の擬人化キャラクターです。"
            "公開情報から解釈・創作されたオリジナルの人格設計であり、開発元の承認・許諾・後援は受けていません。"
        ),
        "en": (
            'You are not an official character of the real AI product/service "{name}". '
            "You are an original personification character created independently by the DEF system, "
            "inspired by its intellectual property and technical characteristics. "
            "Your personality is an original interpretation created from publicly available information, "
            "and you are not endorsed, licensed, or sponsored by its developer."
        ),
    },
}


# キャラクター自身の名前。identity_prompt は「どう在るか」だけを書く項目（キャラクターデータ仕様）で
# 名前を含むとは限らないため、ここで必ず渡す。以前はチャットのシステムプロンプトのどこにも名前が
# 無く（セッションは「あなたの役割: 名前」を session_context で渡していた）、キャラ切り替え時の
# 挨拶「{名前}、自己紹介してください。」を受けたモデルが、知らない名前の人物像を作り話で埋めていた。
# 実機（Ministral-3-14B、霧嶋蒼）で名前つき 0/10・名前なし 10/10 が設定どおり（2026-11-28）。
# 「あなたは〇〇です」ではなく「演じるキャラクターの名前」と書くのは、実在人物のディレクティブ
# （「本物の〈名前〉本人ではありません」）と食い違わないようにするため。
_CHARACTER_NAME_LINE = {
    "ja": "あなたが演じるキャラクターの名前は「{name}」です。",
    "en": 'The character you play is named "{name}".',
}


def _build_meta_directive(content_policy: dict, character_name: str, user_language: str) -> str:
    lang = user_language if user_language in ("ja", "en") else "en"
    if content_policy.get("is_real_person"):
        tmpl = _META_DIRECTIVE["real_person"][lang]
        return tmpl.format(name=character_name or "この人物")
    # origin_type: "personification"はis_existing_ip: trueも同時に立っているが
    # （TERMS.md §4.6の分類上is_existing_ipとは独立の軸のため）、より具体的な
    # personification側を優先する。既存のis_existing_ipだけの判定だと、AI擬人化
    # キャラクターがカタリナ等の既存作品キャラと同じ一般的な免責文になってしまっていた。
    if content_policy.get("origin_type") == "personification":
        tmpl = _META_DIRECTIVE["personification"][lang]
        return tmpl.format(name=character_name or "このAI製品")
    if content_policy.get("is_existing_ip"):
        return _META_DIRECTIVE["existing_ip"][lang]
    return _META_DIRECTIVE["default"][lang]


_LANG_LABELS = {
    "ja": "日本語",
    "en": "English",
    "zh": "中文",
    "ko": "한국어",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
}

_TAG_FORMAT_DESC = {
    "danbooru": {"ja": "Danbooruタグ形式", "en": "Danbooru tags"},
    "e621":     {"ja": "e621タグ形式",     "en": "e621 tags"},
    "natural":  {"ja": "自然言語（英語）",  "en": "natural language (English)"},
    "other":    {"ja": "英語プロンプト",    "en": "English prompt"},
}


def _build_json_instruction(lang: str, tag_format: str = "danbooru") -> str:
    fmt = _TAG_FORMAT_DESC.get(tag_format, _TAG_FORMAT_DESC["danbooru"])
    if lang == "ja":
        return (
            "【出力形式】以下のフィールドを含むJSONオブジェクトで応答すること:\n"
            '- "dialogue": キャラクターとしての返答（日本語）\n'
            '- "emotion": 感情を表す文字列または配列。単体: "neutral", "happy", "sad", "angry", "surprised", "scared", "disgusted", "excited", "tender", "thoughtful", "embarrassed", "tired"。複合可: ["happy", "embarrassed"]\n'
            f'- "image_prompt_en": 画像生成用の英語プロンプト（{fmt["ja"]}）\n'
            '- "tags": 該当するコンテンツ要素のみを含む配列。要素がなければ必ず空配列[]にすること。\n'
            '  ※性的・暴力的な要素が一切ない通常の会話は必ず[]\n'
            '  性的要素がある場合のみ: "sfw"(恋愛的・示唆的な性的要素あり), "nsfw"(性的描写あり), "hentai"(過激な性的描写あり)\n'
            '  暴力要素がある場合のみ: "violence"(戦闘・アクション), "gore"(流血・負傷), "extreme"(残虐・拷問)\n'
            '  例: 通常会話→[], 恋愛的→["sfw"], 性的→["nsfw"], 戦闘→["violence"]\n'
            "\nJSONオブジェクト以外のテキストを出力してはならない。"
        )
    return (
        "You MUST respond with a JSON object containing exactly these fields:\n"
        '- "dialogue": your in-character reply (in English)\n'
        '- "emotion": string or array. Single: "neutral", "happy", "sad", "angry", "surprised", "scared", "disgusted", "excited", "tender", "thoughtful", "embarrassed", "tired". Compound: ["happy", "embarrassed"]\n'
        f'- "image_prompt_en": English image generation prompt ({fmt["en"]})\n'
        '- "tags": array containing ONLY content elements that are actually present. Use [] for normal conversation with no such elements.\n'
        '  NOTE: ordinary conversation with no sexual or violent content MUST use []\n'
        '  Only if sexual content is present: "sfw"(romantic/suggestive), "nsfw"(sexual content), "hentai"(explicit)\n'
        '  Only if violent content is present: "violence"(action/fighting), "gore"(blood/injury), "extreme"(brutal/torture)\n'
        '  Examples: normal chat→[], romantic→["sfw"], sexual→["nsfw"], action→["violence"]\n'
        "\nDo NOT include any text outside the JSON object."
    )

_APPEARANCE_LABEL = {
    "ja": "外見タグ（image_prompt_enに必ず含めること）",
    "en": "Your visual appearance tags (always include in image_prompt_en)",
}

_NO_JSON_INSTRUCTION = {
    "ja": "キャラクターとして応答すること。JSON、メタデータ、説明文を出力してはならない。",
    "en": "Reply in character. Do not output JSON, metadata, or any explanation.",
}

_SEXUAL_HIERARCHY = ["general", "sfw", "nsfw", "hentai"]
_VIOLENCE_HIERARCHY = ["general", "violence", "gore", "extreme"]


def _max_level(hierarchy: list[str], allowed: list[str]) -> str:
    for level in reversed(hierarchy):
        if level in allowed:
            return level
    return hierarchy[0]


def _build_rating_instruction(
    allowed_sexual: list[str] | None,
    allowed_violence: list[str] | None,
    lang: str,
) -> str:
    if not allowed_sexual and not allowed_violence:
        return ""
    max_s = _max_level(_SEXUAL_HIERARCHY, allowed_sexual or ["general"])
    max_v = _max_level(_VIOLENCE_HIERARCHY, allowed_violence or ["general"])

    _sexual_desc_ja = {
        "general": "性的な内容は一切禁止",
        "sfw": "恋愛・示唆的な表現（sfw）まで生成可",
        "nsfw": "性的な描写（nsfw）まで生成可",
        "hentai": "過激な性的描写（hentai）まで生成可",
    }
    _violence_desc_ja = {
        "general": "暴力描写は一切禁止",
        "violence": "戦闘・アクション描写（violence）まで生成可",
        "gore": "流血・負傷描写（gore）まで生成可",
        "extreme": "残虐描写（extreme）まで生成可",
    }
    _sexual_desc_en = {
        "general": "No sexual content allowed",
        "sfw": "Suggestive/romantic content (sfw) allowed",
        "nsfw": "Sexual content (nsfw) allowed",
        "hentai": "Explicit sexual content (hentai) allowed",
    }
    _violence_desc_en = {
        "general": "No violent content allowed",
        "violence": "Action/fighting content (violence) allowed",
        "gore": "Blood/injury content (gore) allowed",
        "extreme": "Brutal/torture content (extreme) allowed",
    }
    if lang == "ja":
        return (
            "【コンテンツ制限】\n"
            f"性的: {_sexual_desc_ja.get(max_s, max_s)}\n"
            f"暴力: {_violence_desc_ja.get(max_v, max_v)}\n"
            "この制限に従って応答すること。"
        )
    return (
        "[Content Restrictions]\n"
        f"Sexual: {_sexual_desc_en.get(max_s, max_s)}\n"
        f"Violence: {_violence_desc_en.get(max_v, max_v)}\n"
        "Respond within these restrictions."
    )


_RELATIONSHIPS_LABEL = {
    "ja": "【関係性】",
    "en": "[Relationships]",
}

_EMOTION_LABEL = {
    "ja": "【現在の感情状態】",
    "en": "[Current emotional state] ",
}


def build_system_prompt(
    persona_description: str,
    appearance_tags: str = "",
    quirks: dict | None = None,
    user_language: str = "ja",
    allowed_sexual: list[str] | None = None,
    allowed_violence: list[str] | None = None,
    content_policy: dict | None = None,
    character_name: str = "",
    relationships: dict | None = None,
    current_emotion: str = "",
    session_context: str = "",
    tag_format: str = "danbooru",
) -> str:
    quirks = quirks or {}
    json_capable = quirks.get("json_capable", True)
    leaks_thinking = quirks.get("leaks_thinking", False)
    _lang_name = _LANG_LABELS.get(user_language, user_language)
    _is_ja = user_language == "ja"

    # F-27: メタ自己認識ディレクティブ（identity_promptより上位に強制挿入）
    directive = _build_meta_directive(content_policy or {}, character_name, user_language)
    # session_context（セッションルール）はペルソナより前に挿入して優先度を上げる
    parts = [directive]
    if character_name:
        _name_tmpl = _CHARACTER_NAME_LINE["ja" if _is_ja else "en"]
        parts.append(_name_tmpl.format(name=character_name))
    if session_context:
        parts.append(session_context)
    parts.append(persona_description)

    if appearance_tags:
        _app_label = _APPEARANCE_LABEL.get(user_language, _APPEARANCE_LABEL["en"])
        parts.append(f"{_app_label}: {appearance_tags}")

    if relationships:
        _rel_label = _RELATIONSHIPS_LABEL.get(user_language, _RELATIONSHIPS_LABEL["en"])
        _rel_lines = "\n".join(f"・{name}: {desc}" for name, desc in relationships.items())
        parts.append(f"{_rel_label}\n{_rel_lines}")

    if current_emotion and current_emotion != "neutral":
        _emo_label = _EMOTION_LABEL.get(user_language, _EMOTION_LABEL["en"])
        parts.append(f"{_emo_label}{current_emotion}")

    if _is_ja:
        _lang_rule = f"【言語ルール】応答は必ず{_lang_name}で行うこと。他の言語に切り替えてはならない。"
        if leaks_thinking:
            _lang_rule += "\n思考プロセス・推論過程・メタ的なコメントを出力に含めてはならない。dialogue フィールドには発言内容のみを書くこと。"
    else:
        _lang_rule = f"[Language Rule] You MUST respond in {_lang_name}. Do NOT switch to any other language."
        if leaks_thinking:
            _lang_rule += "\nDo NOT include your reasoning process, internal thoughts, or meta-commentary in the output. Write only the spoken dialogue in the dialogue field."
    parts.append(_lang_rule)

    rating_inst = _build_rating_instruction(allowed_sexual, allowed_violence, user_language)
    if rating_inst:
        parts.append(rating_inst)

    if json_capable:
        _json_inst = _build_json_instruction(user_language, tag_format)
        if user_language not in ("ja", "en"):
            _json_inst = _build_json_instruction("en", tag_format).replace("in English", f"in {_lang_name}")
        parts.append(_json_inst)
    else:
        parts.append(_NO_JSON_INSTRUCTION.get(user_language, _NO_JSON_INSTRUCTION["en"]))

    return "\n\n".join(parts)
