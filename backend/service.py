import json
import time
from uuid import uuid4

from .ai import ModelError, run_interview
from .db import ProjectError, dump, get_experience, insert_version, now, validate_scope
from .evidence import verify
from .experience_context import context_for_store, discard_changed_refs, record_manual_context, save_version_details, verify_context
from .models import BusinessContext, Evidence, LABELS, missing_fields
from .product_identity import binding


def draft_view(row):
    data = json.loads(row["data"]) if row["data"] else None
    return {
        "id": row["id"], "revision": row["revision"], "state": row["state"],
        "transcript": json.loads(row["transcript"]), "questions": row["questions"],
        "experience": data, "missing_fields": missing_fields(data),
        "issues": json.loads(row["issues"]), "provenance": row["provenance"],
        "experience_id": row["experience_id"], "base_version": row["base_version"],
        "allow_share": False, "link_history": bool(row["link_history"]),
    }


def get_draft(db, draft_id, scope):
    validate_scope(db, scope, writable=True)
    row = db.execute("""SELECT d.*,
        EXISTS(SELECT 1 FROM experience_history_links h WHERE h.experience_id=d.experience_id AND h.version=d.base_version) AS link_history
        FROM drafts d WHERE d.id=? AND d.scope=?""", (draft_id, scope.model_dump_json())).fetchone()
    if not row:
        raise ProjectError(404, "在当前门店身份下找不到该草稿。")
    return row


def resume_draft(database, draft_id, scope):
    with database.connect(write=True) as db:
        row = get_draft(db, draft_id, scope)
        if row["state"] == "busy" and row["busy_until"] < time.time():
            db.execute(
                "UPDATE drafts SET state='open', revision=revision+1, busy_until=NULL, updated_at=? WHERE id=?",
                (now(), draft_id),
            )
            row = get_draft(db, draft_id, scope)
        return draft_view(row)


def check_revision(row, revision, states):
    if row["revision"] != revision or row["state"] not in states:
        raise ProjectError(409, "草稿状态已变化或正在处理，请重新打开后再试。")


def make_draft(database, scope, mode, experience_id=None):
    with database.connect(write=True) as db:
        validate_scope(db, scope, writable=True)
        draft_id = uuid4().hex
        state, source = ("open", "ai") if mode == "interview" else ("review", "manual")
        base_version, data, transcript = None, None, "[]"
        if experience_id:
            previous = get_experience(db, scope.region, experience_id)
            if previous["store_id"] != scope.store_id or previous["manager_id"] != scope.manager_id:
                raise ProjectError(403, "请切换到原贡献店长身份更新这条经验。")
            base_version, data, transcript = previous["version"], previous["data"], previous["transcript"]
            source = "ai" if previous["provenance"] == "ai" else "manual"
        db.execute(
            """INSERT INTO drafts
               (id, scope, state, provenance, experience_id, base_version, data, transcript, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (draft_id, scope.model_dump_json(), state, source, experience_id, base_version, data, transcript, now()),
        )
        return draft_view(get_draft(db, draft_id, scope))


def interview_step(database, provider, draft_id, request):
    with database.connect(write=True) as db:
        row = get_draft(db, draft_id, request.scope)
        expired = row["state"] == "busy" and row["busy_until"] < time.time()
        check_revision(row, request.revision, {"open", "busy"} if expired else {"open"})
        if not provider.configured:
            raise ProjectError(503, "DeepSeek 尚未配置。请使用手工录入。")
        transcript = json.loads(row["transcript"])
        if request.operation == "reply" and (not transcript or transcript[-1] != {"role": "manager", "text": request.message}):
            if transcript and transcript[-1]["role"] == "manager":
                raise ProjectError(409, "上一条店长消息尚未处理，请重试或结束访谈。")
            transcript.append({"role": "manager", "text": request.message})
        if not transcript:
            raise ProjectError(422, "请先输入至少一条店长发言。")
        revision = row["revision"] + 1
        questions = row["questions"]
        remaining = 0 if request.operation == "finish" else 2 - questions
        known_store = context_for_store(db, request.scope)
        db.execute(
            "UPDATE drafts SET state='busy', revision=?, transcript=?, busy_until=?, updated_at=? WHERE id=?",
            (revision, dump(transcript), time.time() + 90, now(), draft_id),
        )
    # 网络调用在事务之外执行，正在等待的访谈不会锁住区域经验库。
    error, issues, data, state = None, [], None, "open"
    try:
        reply, issues = run_interview(provider, transcript, remaining, known_store)
        if reply.action == "ask":
            transcript.append({"role": "assistant", "text": reply.question})
            questions += 1
        else:
            state = "review"
            data = reply.experience.model_dump_json()
    except ModelError as failure:
        error = failure
    with database.connect(write=True) as db:
        result = db.execute(
            """UPDATE drafts SET state=?, revision=revision+1, questions=?, transcript=?, data=?,
               issues=?, busy_until=NULL, updated_at=? WHERE id=? AND revision=? AND state='busy'""",
            (state, questions, dump(transcript), data, dump(issues), now(), draft_id, revision),
        )
        if not result.rowcount:
            raise ProjectError(409, "草稿状态已变化，请重新打开后再试。")
        return draft_view(get_draft(db, draft_id, request.scope)), error


def transition_draft(database, draft_id, request, discard=False):
    with database.connect(write=True) as db:
        row = get_draft(db, draft_id, request.scope)
        expired = row["state"] == "busy" and row["busy_until"] < time.time()
        check_revision(row, request.revision, {"open", "review", "busy"} if expired else {"open", "review"})
        state = "cancelled" if discard else "review"
        # 已有 AI 草稿继续保留原有证据约束，人工整理只用于未生成草稿的访谈。
        provenance = row["provenance"] if row["data"] else "manual"
        db.execute(
            "UPDATE drafts SET state=?, provenance=?, revision=revision+1, busy_until=NULL, updated_at=? WHERE id=?",
            (state, provenance, now(), draft_id),
        )
        return draft_view(get_draft(db, draft_id, request.scope))


def confirm_draft(database, draft_id, request):
    with database.connect(write=True) as db:
        row = get_draft(db, draft_id, request.scope)
        check_revision(row, request.revision, {"review"})
        stamp = now()
        transcript = json.loads(row["transcript"])
        if request.note:
            if len(transcript) >= 80:
                raise ProjectError(422, "依据条目已达上限，请使用已有原文依据。")
            transcript.append({"role": "note", "text": request.note, "manager_supplement": True})
        experience = request.experience
        if experience.category == "价格促销" and experience.execution_status is None:
            raise ProjectError(422, "请由店长选择并确认促销执行状态。无法确认时选择「不确定」。")
        if experience.category == "价格促销" and experience.strategy_type is None:
            raise ProjectError(422, "请选择实际的价格策略类型。无法确认时选择「其他或不确定」。")
        if row["provenance"] == "manual" and row["data"]:
            previous = json.loads(row["data"])
            evidence = dict(experience.evidence)
            for key, refs in experience.evidence.items():
                if getattr(experience, key) != previous.get(key) and [ref.model_dump() for ref in refs] == previous.get("evidence", {}).get(key):
                    del evidence[key]
            prior_context = previous.get("business_context")
            context = discard_changed_refs(experience.business_context, BusinessContext.model_validate(prior_context) if prior_context else None)
            experience = experience.model_copy(update={"evidence": evidence, "business_context": context})
        ai_source = row["provenance"] == "ai"
        issues = verify(experience, transcript, require_grounding=ai_source)
        issues.extend(verify_context(experience.business_context, transcript, ai_source))
        issues.extend(binding(experience)[1])
        if issues:
            raise ProjectError(422, "确认前请复核以下内容。" + " ".join(issues))
        if row["provenance"] == "manual":
            # 人工填写内容本身是本版本的来源，沿用经人工编辑确认的引文。
            evidence = dict(experience.evidence)
            lines = []
            fields = []
            for key, label in LABELS.items():
                value = getattr(experience, key)
                if value is None or key in evidence:
                    continue
                suffix = "%" if key == "discount_pct" else (" 元" if key == "markdown_amount" else "")
                quote = "{}：{}{}".format(label, value, suffix)
                if sum(map(len, lines)) + len(quote) + len(lines) > 1800:
                    if len(transcript) >= 80:
                        raise ProjectError(422, "依据条目已达上限。")
                    transcript.append({"role": "note", "text": "\n".join(lines)})
                    for field, line in fields:
                        evidence[field] = [Evidence(turn=len(transcript), quote=line)]
                    lines, fields = [], []
                lines.append(quote)
                fields.append((key, quote))
            if lines:
                if len(transcript) >= 80:
                    raise ProjectError(422, "依据条目已达上限。")
                transcript.append({"role": "note", "text": "\n".join(lines)})
                for field, line in fields:
                    evidence[field] = [Evidence(turn=len(transcript), quote=line)]
            context = record_manual_context(experience.business_context, transcript)
            experience = experience.model_copy(update={"evidence": evidence, "business_context": context})
        version = 1
        if row["experience_id"]:
            experience_id = row["experience_id"]
            current = get_experience(db, request.scope.region, experience_id)
            if current["version"] != row["base_version"]:
                raise ProjectError(409, "当前版本已有更新，请重新打开详情再编辑。")
            version = current["version"] + 1
            db.execute("UPDATE experiences SET current_version=? WHERE id=?", (version, experience_id))
        else:
            experience_id = "PS-" + uuid4().hex[:12].upper()
            db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,0,?)",
                       (experience_id, request.scope.region, request.scope.store_id, request.scope.manager_id, stamp))
        insert_version(db, experience_id, version, experience, transcript, row["provenance"], stamp)
        save_version_details(db, request, experience_id, version, row["base_version"], transcript, row["provenance"])
        db.execute(
            "UPDATE drafts SET state='confirmed', experience_id=?, revision=revision+1, updated_at=? WHERE id=?",
            (experience_id, stamp, draft_id),
        )
        return get_experience(db, request.scope.region, experience_id)
