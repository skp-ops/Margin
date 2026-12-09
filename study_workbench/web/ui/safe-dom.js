/** Explicit DOM helpers for trusted markup and icons. */
const TRUSTED_HTML = Symbol("periodical-trusted-html");

window.trustedHTML = function trustedHTML(markup) {
  return Object.freeze({ [TRUSTED_HTML]: String(markup ?? "") });
};

window.setTrustedHTML = function setTrustedHTML(element, markup) {
  if (!element || !markup || !(TRUSTED_HTML in markup)) {
    throw new TypeError("setTrustedHTML requires a value created by trustedHTML().");
  }
  element.innerHTML = markup[TRUSTED_HTML];
  return element;
};

window.createSvgIcon = function createSvgIcon(iconId) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `#${iconId}`);
  svg.appendChild(use);
  return svg;
};
