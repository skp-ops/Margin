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
  { estimateOnly = false } = {}
) {
  return {
    article_uid: String(articleUid || ""),
    paragraph_index: Math.max(0, Number(session.paragraphIndex) || 0),
    question: String(question || "").trim(),
    thread_id: String(session.threadId || ""),
    selection: session.selection || null,
    estimate_only: estimateOnly === true,
    models: modelChainForTask(),
    options: {
      fallback_limit: state.route.fallbackLimit,
      max_attempts: state.route.maxAttempts,
    },
  };
}

window.qaSessionConflictReset = function qaSessionConflictReset(session) {
  session.threadId = "";
  session.turns = [];
  session.error = "对话上下文已变化，已为你开启新对话，请再次提交。";
}

window.qaSessionErrorText = function qaSessionErrorText(error, fallbackPrefix = "回答失败") {
  if (error?.status === 409) {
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
