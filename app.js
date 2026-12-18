/* WeChatBot Desktop landing page — small, dependency-free enhancements. */
(function () {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  /* ---------- mobile navigation ---------- */
  const navToggle = $("#navToggle");
  const mobileNav = $("#mobileNav");
  function setNav(open) {
    if (!navToggle || !mobileNav) return;
    navToggle.setAttribute("aria-expanded", String(open));
    navToggle.setAttribute("aria-label", open ? "关闭菜单" : "打开菜单");
    mobileNav.classList.toggle("open", open);
  }
  if (navToggle && mobileNav) {
    navToggle.addEventListener("click", () => {
      setNav(navToggle.getAttribute("aria-expanded") !== "true");
    });
    $$("a", mobileNav).forEach((a) => a.addEventListener("click", () => setNav(false)));
    document.addEventListener("click", (event) => {
      if (navToggle.getAttribute("aria-expanded") !== "true") return;
      if (navToggle.contains(event.target) || mobileNav.contains(event.target)) return;
      setNav(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") setNav(false);
    });
  }

  /* ---------- screenshot lightbox ---------- */
  const dialog = $("#lightbox");
  const lightboxImage = $("#lightboxImage");
  const lightboxCaption = $("#lightboxCaption");
  const lightboxClose = $("#lightboxClose");

  function openLightbox(button) {
    const full = button.getAttribute("data-full");
    const caption = button.getAttribute("data-caption") || "";
    const img = button.querySelector("img");
    if (!full) return;
    if (!dialog || typeof dialog.showModal !== "function") {
      window.open(full, "_blank", "noopener");
      return;
    }
    lightboxImage.src = full;
    lightboxImage.alt = img ? img.alt : caption;
    lightboxCaption.textContent = caption;
    dialog.showModal();
    document.documentElement.style.overflow = "hidden";
  }
  function closeLightbox() {
    if (!dialog || !dialog.open) return;
    dialog.close();
  }
  $$(".shot").forEach((button) => {
    button.addEventListener("click", () => openLightbox(button));
  });
  if (lightboxClose) lightboxClose.addEventListener("click", closeLightbox);
  if (dialog) {
    dialog.addEventListener("close", () => {
      document.documentElement.style.overflow = "";
      lightboxImage.removeAttribute("src");
    });
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) closeLightbox();
    });
  }

  /* ---------- copy SHA-256 ---------- */
  const copyBtn = $("#copySha");
  const shaValue = $("#shaValue");
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (err) {
        /* fall through to the selection-based fallback */
      }
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (err) {
      ok = false;
    }
    area.remove();
    return ok;
  }
  if (copyBtn && shaValue) {
    copyBtn.addEventListener("click", async () => {
      const label = copyBtn.querySelector("span");
      const original = label ? label.textContent : "复制";
      const ok = await copyText(shaValue.textContent.trim());
      copyBtn.classList.toggle("copied", ok);
      if (label) label.textContent = ok ? "已复制" : "复制失败";
      window.setTimeout(() => {
        copyBtn.classList.remove("copied");
        if (label) label.textContent = original;
      }, 1800);
    });
  }

  /* ---------- graceful anchor focus for accessibility ---------- */
  $$('a[href^="#"]').forEach((link) => {
    link.addEventListener("click", () => {
      const id = link.getAttribute("href");
      if (!id || id === "#") return;
      const target = document.querySelector(id);
      if (target && target.tabIndex < 0) target.setAttribute("tabindex", "-1");
    });
  });
})();
