/* =========================================================
   CQR Banking Assistant - Application interactions
   ========================================================= */

document.addEventListener("DOMContentLoaded", () => {
  const sidebar = document.getElementById("admioSidebar");
  const overlay = document.getElementById("sidebarOverlay");

  const openButton = document.getElementById("sidebarToggle");
  const closeButton = document.getElementById("sidebarClose");

  const userTrigger = document.getElementById("sidebarUserTrigger");
  const userButton = document.getElementById("sidebarUserBtn");
  const profilePopup = document.getElementById("sidebarProfilePopup");
  const profileClose = document.getElementById("sidebarProfileClose");

  /* ---------------- Sidebar ---------------- */

  function openSidebar() {
    sidebar?.classList.add("is-open");
    overlay?.classList.add("is-visible");
    openButton?.setAttribute("aria-expanded", "true");
    document.body.classList.add("sidebar-open");
  }

  function closeSidebar() {
    sidebar?.classList.remove("is-open");
    overlay?.classList.remove("is-visible");
    openButton?.setAttribute("aria-expanded", "false");
    document.body.classList.remove("sidebar-open");
  }

  openButton?.addEventListener("click", openSidebar);
  closeButton?.addEventListener("click", closeSidebar);
  overlay?.addEventListener("click", closeSidebar);

  sidebar?.querySelectorAll(".nav-link").forEach((link) => {
    link.addEventListener("click", closeSidebar);
  });

  /* ---------------- Profile popup ---------------- */

  function openProfile() {
    if (!profilePopup) return;

    profilePopup.classList.add("is-open");
    userButton?.setAttribute("aria-expanded", "true");
  }

  function closeProfile() {
    profilePopup?.classList.remove("is-open");
    userButton?.setAttribute("aria-expanded", "false");
  }

  function toggleProfile() {
    if (profilePopup?.classList.contains("is-open")) {
      closeProfile();
    } else {
      openProfile();
    }
  }

  userButton?.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleProfile();
  });

  userTrigger?.addEventListener("click", (event) => {
    if (
      event.target.closest("button") ||
      event.target.closest("a") ||
      event.target.closest(".sidebar-profile-popup")
    ) {
      return;
    }

    toggleProfile();
  });

  profileClose?.addEventListener("click", (event) => {
    event.stopPropagation();
    closeProfile();
  });

  document.addEventListener("click", (event) => {
    if (
      profilePopup?.classList.contains("is-open") &&
      !userTrigger?.contains(event.target)
    ) {
      closeProfile();
    }
  });

  /* ---------------- Keyboard accessibility ---------------- */

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeSidebar();
      closeProfile();
    }
  });

  /* ---------------- Initial state ---------------- */

  closeSidebar();
  closeProfile();
});
/* ============================================================
   APPLICATION AVATAR GENERATOR
   Generates initials from data-name without external libraries.
   ============================================================ */

window.initAvatars = function (root = document) {
  root.querySelectorAll(".avatar-gen").forEach((el) => {
    const name = (el.dataset.name || "").trim();
    const bg = el.dataset.bg || "#7C3AED";
    const size = parseInt(el.dataset.size, 10) || 0;

    const parts = name.split(/\s+/).filter(Boolean);

    const initials = parts.length >= 2
      ? (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
      : name.substring(0, 2).toUpperCase();

    el.textContent = initials;
    el.style.background = bg.startsWith("#") ? bg : `#${bg}`;

    if (size && !el.offsetWidth) {
      el.style.width = `${size}px`;
      el.style.height = `${size}px`;
    }

    const actualSize = size || parseInt(el.style.width, 10) || 40;
    el.style.fontSize = `${Math.max(10, Math.round(actualSize * 0.38))}px`;
    el.setAttribute("aria-label", name || "User");
  });
};

document.addEventListener("DOMContentLoaded", () => {
  window.initAvatars();
});
