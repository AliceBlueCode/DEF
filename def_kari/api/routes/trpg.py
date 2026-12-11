"""TRPG API routes: rulebook management and dice rolling."""

import json
import os

from fastapi import APIRouter
from pydantic import BaseModel

from def_kari.trpg import registry, resources
from def_kari.trpg.rule_engine import roll_dice, opposed_check

router = APIRouter()

# ルールブックとシナリオの置き場所と読み込みは def_kari/trpg/resources.py にまとめた（B-010）。


def _load_rulebooks() -> dict:
    return resources.all_rulebooks()


def _safe_dice_notation(rulebook: dict) -> str:
    try:
        return registry.call_rule(registry.for_rulebook(rulebook), "dice_notation", rulebook)
    except registry.RuleSystemError:
        return ""


@router.get("/rulebooks")
def list_rulebooks():
    listing = [(bid, b, perms) for bid, b, perms in resources.rulebook_listing() if bid != "blank_template"]
    if not listing:
        # 空の一覧ではなく、置き場所の設定を案内する（B-019。def_original は DEF-Rulebook にある）
        return {"rulebooks": [], "notice": "no_rulebooks",
                "message": "No rulebooks found. Set TRPG_RULEBOOK_REPO_PATHS (for example, to DEF-Rulebook)."}
    extra = {}
    if not os.environ.get("TRPG_RULEBOOK_REPO_PATHS", "").strip():
        # 自分のルールブックだけがある（DEF-Rulebook を設定していない）人にも、DEF(仮)ルールの置き場所を知らせる。
        # アップグレードした人が、DEF(仮)ルールの卓が戻らない理由に気づけるように（全体レビュー第3回の🔴2）
        extra = {"notice": "no_repo",
                 "message": "TRPG_RULEBOOK_REPO_PATHS is not set. The DEF(kari) rules are in DEF-Rulebook."}
    return {
        **extra,
        "rulebooks": [
            {
                "id": bid,
                "label": b.get("label", bid),
                "rule_system_name": b.get("rule_system_name", ""),
                "dice_system": _safe_dice_notation(b),
                "private": False,
                "credits": perms["credits"],  # B-023
                "credit_links": perms.get("credit_links") or {},  # B-023（manifest の credit_url）
                "online_sessions": perms["online_sessions"],  # B-022（画面で「オンライン不可」と出す）
            }
            for bid, b, perms in listing
        ]
    }


@router.get("/rulebooks/{rulebook_id}/campaigns")
def list_campaigns(rulebook_id: str):
    """そのルールブックで再開できる続きもの（キャンペーン）の一覧（persistence の口。差し込み口 10）。

    再開は、卓を作るときに `campaign_id` を付けて行う（S-310）。口を持たないルールシステムは空の一覧。
    口が失敗したら、閉じる側（何も示さない）に倒し、理由を返す。このルートは公開用のポートには無い。
    `uses_campaigns`: そのルールブックの卓は続きものから作る（persistence の口を持つ）。画面は、これが真なら
    キャンペーンを選ぶ欄を出し、選ぶまで卓を作らせない。
    `can_create`: 卓を作るときに、参加者の「ゲームキャラ設定」のシートから新しい続きものを作れる（ルールシステムが
    `create_campaign` を持つ。2026-12-11）。
    """
    from def_kari.trpg import plugin_hooks
    if not resources.is_safe_id(rulebook_id):
        return {"error": "Invalid rulebook ID"}
    rulebook = resources.load_rulebook(rulebook_id)
    system = registry.for_rulebook(rulebook) if rulebook else None
    out = plugin_hooks.call(None, "persistence", "list_campaigns", rulebook_id, system=system)
    if out is plugin_hooks.NOT_HANDLED:
        return {"campaigns": [], "uses_campaigns": False, "can_create": False}
    campaigns = []
    for c in out if isinstance(out, list) else []:
        if isinstance(c, dict) and resources.is_safe_id(str(c.get("id", ""))):
            campaigns.append({"id": c["id"], "title": str(c.get("title", c["id"]))})
    return {"campaigns": campaigns, "uses_campaigns": True,
            "can_create": callable(getattr(system, "create_campaign", None))}


@router.get("/rulebooks/{rulebook_id}")
def get_rulebook(rulebook_id: str):
    if not resources.is_safe_id(rulebook_id):
        return {"error": "Invalid rulebook ID"}
    path = resources.find_rulebook_file(rulebook_id)
    if path is not None:
        try:
            return {"content": path.read_text(encoding="utf-8"), "id": rulebook_id}
        except OSError as e:
            return {"error": str(e)}
    return {"error": f"Rulebook '{rulebook_id}' not found"}


class SaveRulebookRequest(BaseModel):
    content: str


@router.put("/rulebooks/{rulebook_id}")
def save_rulebook(rulebook_id: str, req: SaveRulebookRequest):
    if not resources.is_safe_id(rulebook_id):
        return {"error": "Invalid rulebook ID"}
    try:
        data = json.loads(req.content)
    except json.JSONDecodeError as e:
        return {"error": f"Invalid JSON: {e}"}
    # 検証はルールブックのルールシステムに任せる（B-003）。知らないルールシステムは保存しない（B-002）。
    system = registry.for_rulebook(data) if isinstance(data, dict) else registry.get(registry.DEFAULT_RULE_SYSTEM)
    if system is None:
        return {"error": "Validation failed", "details": [f"unknown rule_system: {registry.rule_system_of(data)!r}"]}
    try:
        errors = registry.call_rule(system, "validate_rulebook", data)
    except registry.RuleSystemError as e:
        return {"error": "Validation failed", "details": [str(e)]}
    if errors:
        return {"error": "Validation failed", "details": errors}

    # 外部のリポジトリやプラグインのルールブックは、ここから書き換えない（そのリポジトリで直す）
    source = resources.rulebook_source(rulebook_id)
    if source is not None and source.kind != "local":
        return {"error": f"Rulebook '{rulebook_id}' comes from {source.label}; edit it there"}
    target = resources.find_rulebook_file(rulebook_id)
    if target is None:
        target = resources.new_rulebook_file(rulebook_id)

    tmp = str(target) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, str(target))
    return {"status": "ok", "id": rulebook_id}


# ── シナリオ ──────────────────────────────────────────────────────

def _load_scenarios() -> dict:
    return resources.all_scenarios()


@router.get("/scenarios")
def list_scenarios():
    scenarios = _load_scenarios()
    return {
        "scenarios": [
            {
                "id": sid,
                "label": s.get("title", sid),
                "synopsis": s.get("synopsis", ""),
                "rulebook_id": s.get("rulebook_id", ""),
                "credits": perms["credits"],  # B-023（シナリオのまとまりの分だけ）
                "credit_links": perms.get("credit_links") or {},
                "online_sessions": perms["online_sessions"],  # B-022
            }
            for sid, s, perms in resources.scenario_listing()
        ]
    }


@router.get("/scenarios/{scenario_id}")
def get_scenario(scenario_id: str):
    if not resources.is_safe_id(scenario_id):
        return {"error": "Invalid scenario ID"}
    path = resources.find_scenario_file(scenario_id)
    if path is not None:
        try:
            return {"content": path.read_text(encoding="utf-8"), "id": scenario_id}
        except OSError as e:
            return {"error": str(e)}
    return {"error": f"Scenario '{scenario_id}' not found"}


# ── ダイス ────────────────────────────────────────────────────────

class DiceRollRequest(BaseModel):
    notation: str
    session_id: str = ""
    skill_value: int = 0
    rulebook_id: str = ""
    character_id: str = ""
    stat_name: str = ""
    is_skill: bool = False  # True=技能値直接（×5しない）
    is_stat: bool = False   # True=能力値生判定（untrained_success_condition を使用）


def compute_dice_judgment(
    notation: str,
    skill_value: int = 0,
    rulebook_id: str = "",
    is_skill: bool = False,
    is_stat: bool = False,
    system=None,
) -> dict:
    """ダイスロール＋判定計算のみを行う純粋関数（セッション状態には一切触れない）。

    `session.py` の `/{session_id}/dice`（require_player）と、この後の無認証 `/dice`
    （セッション非依存の汎用計算用）の両方から呼ばれる。notation不正時は ValueError。
    """
    result = roll_dice(notation)

    judgment = None
    # 判定するかどうかは、ルールシステムの general_check が決める（def_original は値が 0 以下なら判定しない
    # = None）。以前はここに「値が 0 より大きいとき」が直書きされていて、値 0 が正しい入力のルールシステムでも
    # 判定されなかった（レビュー 2026-11-15 の🟡3）。
    if rulebook_id:
        # 1冊だけ読む（以前は全部のルールブックを読んでいた。判定の条件を外してから、ルールブックのある卓の
        # すべてのダイスがここを通るようになったため。確認のレビュー 2026-11-16 の🟢3）
        rulebook = resources.load_rulebook(rulebook_id)
        # 卓のルールシステム（固定した値）を渡されればそれを使い、無ければルールブックから引く（B-002）
        system = system if system is not None else (registry.for_rulebook(rulebook) if rulebook else None)
        if rulebook and system is not None:
            # 判定はルールブックのルールシステムに任せる（B-003）。def_original は、技能値を直接
            # 使う判定（is_skill）と能力値の生の判定（is_stat）で、判定の型を差し替える。
            # 失敗は RuleSystemError（ValueError）で、呼ぶ側はエラーとして返す（B-027）。
            judgment = registry.call_rule(system, "general_check", result["total"], skill_value, rulebook,
                                          is_skill=is_skill, is_stat=is_stat)

    return {"result": result, "judgment": judgment}


@router.post("/dice")
def dice_roll(req: DiceRollRequest):
    """セッション非依存の汎用ダイス計算。session_id/character_idを渡してもセッション状態は変更しない
    （セッション連動のダイス判定は `POST /api/session/{session_id}/dice` を使うこと）。"""
    try:
        computed = compute_dice_judgment(req.notation, req.skill_value, req.rulebook_id, req.is_skill, req.is_stat)
    except ValueError as e:
        return {"error": str(e)}
    result = computed["result"]
    judgment = computed["judgment"]
    return {
        "notation": result["notation"],
        "rolls": result["rolls"],
        "total": result["total"],
        "modifier": result["modifier"],
        "judgment": judgment,
    }


class DamageRollRequest(BaseModel):
    session_id: str = ""
    character_id: str = ""
    # 必須（B-030）。以前は既定が "def_original" だった。どのルールブックを使うかは呼ぶ側が決める。
    rulebook_id: str


_RULEBOOK_ID_REQUIRED = {"error": "rulebook_id is required"}


@router.post("/damage")
def damage_roll(req: DamageRollRequest):
    """ダメージ表を振る。ダメージ表はルールシステムの側の仕組みで、持たないルールシステムでは使えない
    （B-004・B-030。def_original の実装は `DefOriginal.damage_roll`）。"""
    if not req.rulebook_id:
        return dict(_RULEBOOK_ID_REQUIRED)
    rulebook = resources.load_rulebook(req.rulebook_id)
    if not rulebook:
        return {"error": f"Rulebook '{req.rulebook_id}' not found"}
    system = registry.for_rulebook(rulebook)
    if registry.extension(system, "damage_roll") is None:
        return {"error": "This rule system has no damage table"}
    try:
        return registry.call_rule(system, "damage_roll", rulebook)
    except registry.RuleSystemError as e:
        return {"error": str(e)}


class OpposedCheckRequest(BaseModel):
    attacker_roll: int
    attacker_skill: int
    defender_roll: int
    defender_skill: int
    # 必須（B-030）。以前は既定が "def_original" だった。
    rulebook_id: str


@router.post("/opposed-check")
def opposed_check_endpoint(req: OpposedCheckRequest):
    if not req.rulebook_id:
        return dict(_RULEBOOK_ID_REQUIRED)
    rulebook = resources.load_rulebook(req.rulebook_id)
    if not rulebook:
        return {"error": f"Rulebook '{req.rulebook_id}' not found"}
    result = opposed_check(
        req.attacker_roll, req.attacker_skill,
        req.defender_roll, req.defender_skill,
        rulebook,
    )
    return result
