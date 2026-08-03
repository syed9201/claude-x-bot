(function () {
  var root = document.documentElement;
  var icon = document.getElementById("themeIcon");
  var toggle = document.getElementById("themeToggle");

  function applyIcon(theme) {
    if (!icon) return;
    icon.className = theme === "dark" ? "bi bi-sun" : "bi bi-moon-stars";
  }

  applyIcon(root.getAttribute("data-bs-theme"));

  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = root.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
      root.setAttribute("data-bs-theme", next);
      localStorage.setItem("bot-theme", next);
      applyIcon(next);
    });
  }
})();
