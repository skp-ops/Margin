/** Shared Q&A request core for the article drawer and the conversation page.
 *
 * Both surfaces talk to ``POST /api/qa`` with the same fields; keeping the
 * payload assembly and the conflict-recovery rules here means the drawer and
 * the expanded conversation page can never drift apart again.
 */

window.qaSessionPayload = function qaSessionPayload(
  session,
  articleUid,
  question,
  { estimateOnly = false, budgetConfirmed = false } = {}
) {
  const options = {
    fallback_limit: state.route.fallbackLimit,
    max_attempts: state.route.maxAttempts,
  };
  if (budgetConfirmed) options.budget_confirmed = true;
  return {
    article_uid: String(articleUid || ""),
    paragraph_index: Math.max(0, Number(session.paragraphIndex) || 0),
    question: String(question || "").trim(),
    thread_id: String(session.threadId || ""),
    selection: session.selection || null,
    estimate_only: estimateOnly === true,
    models: modelChainForTask(),
    options,
  };
}

window.qaSessionBudgetMessage = function qaSessionBudgetMessage(error) {
  if (error?.status !== 409 || !error.details) return "";
  try {
    const detail =
      typeof error.details === "string"
        ? JSON.parse(error.details)
        : error.details;
    if (detail.code !== "budget_confirmation_required") return "";
    const violations = Array.isArray(detail.violations)
      ? detail.violations
      : [];
    const lines = violations
      .map((item) => {
        const currency = item.currency || detail.currency || "USD";
        if (item.type === "daily_budget") {
          return `${currency} 今日已花费 ${Number(item.spent_today || 0).toFixed(4)}，本次最坏约 ${Number(item.estimated_worst_case || 0).toFixed(4)}，每日预算为 ${Number(item.budget || 0).toFixed(4)}。`;
        }
        return `${currency} 本次最坏约 ${Number(item.estimated_worst_case || 0).toFixed(4)}，单任务预算为 ${Number(item.budget || 0).toFixed(4)}。`;
      })
      .join("\n");
    return lines || String(error.message || "预计费用超过预算限制。");
  } catch (_) {
    return "";
  }
}

window.qaSessionIsContextConflict = function qaSessionIsContextConflict(error) {
  return error?.status === 409 && !qaSessionBudgetMessage(error);
}

window.qaSessionSubmitAnswer = async function qaSessionSubmitAnswer(
  session,
  articleUid,
  question
) {
  let budgetConfirmed = false;
  let contextRetried = false;
  while (true) {
    try {
      return await requestJSON("/api/qa", {
        method: "POST",
        body: JSON.stringify(
          qaSessionPayload(session, articleUid, question, {
            budgetConfirmed,
          })
        ),
      });
    } catch (error) {
      const budgetMessage = qaSessionBudgetMessage(error);
      if (budgetMessage && !budgetConfirmed) {
        if (
          !window.confirm(
            `${budgetMessage}\n\n仍要确认超预算提交这次问答吗？`
          )
        ) {
          throw error;
        }
        budgetConfirmed = true;
        continue;
      }
      if (qaSessionIsContextConflict(error) && !contextRetried) {
        // Keep the question and selection, but replace the stale server
        // thread. This turns a routine old-context 409 into one silent retry.
        session.threadId = "";
        session.turns = [];
        session.memory = null;
        session.error = "";
        contextRetried = true;
        continue;
      }
      throw error;
    }
  }
};

window.qaSessionConflictReset = function qaSessionConflictReset(session) {
  session.threadId = "";
  session.turns = [];
  session.memory = null;
  session.error = "对话上下文已变化，已为你开启新对话，请再次提交。";
}

window.qaSessionErrorText = function qaSessionErrorText(error, fallbackPrefix = "回答失败") {
  const budgetMessage = qaSessionBudgetMessage(error);
  if (budgetMessage) return budgetMessage;
  if (qaSessionIsContextConflict(error)) {
    return "对话上下文已变化，已为你开启新对话，请再次提交。";
  }
  const detail = String(error?.message || "未知错误");
  if (error?.status === 400 && /模型|配置|Key/i.test(detail)) {
    return "原文问答需要模型配置。请先在设置中配置模型和 API Key。";
  }
  if (error?.status === 422 && detail.includes("问题")) {
    return detail;
  }
  return `${fallbackPrefix}：${detail}。原文阅读不会受影响；可直接再次提交重试。`;
}
