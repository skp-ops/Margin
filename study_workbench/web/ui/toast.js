/** Polite, non-focus-stealing toast notifications. */
window.showToast = function showToast(title, message = "", kind = "info", duration = 4600) {
  const toast = document.createElement("div");
  toast.className = `toast ${kind}`;
  toast.setAttribute("role", kind === "error" ? "alert" : "status");
  toast.setAttribute("aria-atomic", "true");
  const icon = kind === "success" ? "i-check" : kind === "error" ? "i-close" : "i-spark";
  toast.appendChild(window.createSvgIcon(icon));
  const content = document.createElement("div");
  const heading = document.createElement("strong");
  heading.textContent = title;
  content.appendChild(heading);
  if (message) {
    const paragraph = document.createElement("p");
    paragraph.textContent = message;
    content.appendChild(paragraph);
  }
  toast.appendChild(content);
  $("#toastRegion").appendChild(toast);
  window.setTimeout(() => {
    if (!window.prefersReducedMotion()) {
      toast.style.opacity = "0";
      toast.style.transform = "translateY(6px)";
    }
    window.setTimeout(() => toast.remove(), window.prefersReducedMotion() ? 0 : 180);
  }, duration);
}
