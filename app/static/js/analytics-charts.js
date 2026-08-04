(function () {
  // Palette: dataviz skill's validated default (palette.md) - categorical slots 1/2 for
  // identity series, the fixed status pair for genuinely stateful series (completed/failed).
  function palette() {
    var dark = document.documentElement.getAttribute("data-bs-theme") === "dark";
    return {
      blue: dark ? "#3987e5" : "#2a78d6",
      orange: dark ? "#d95926" : "#eb6834",
      good: "#0ca30c",
      critical: "#d03b3b",
      grid: dark ? "#2c2c2a" : "#e1e0d9",
      axis: dark ? "#383835" : "#c3c2b7",
      text: dark ? "#c3c2b7" : "#52514e",
    };
  }

  function destroyCharts() {
    if (!window.__analyticsCharts) return;
    Object.keys(window.__analyticsCharts).forEach(function (key) {
      var chart = window.__analyticsCharts[key];
      if (chart) chart.destroy();
    });
  }

  function axisScales(colors) {
    return {
      x: { grid: { display: false }, ticks: { color: colors.text }, border: { color: colors.axis } },
      y: {
        beginAtZero: true,
        grid: { color: colors.grid, drawTicks: false },
        ticks: { color: colors.text, precision: 0 },
        border: { display: false },
      },
    };
  }

  function renderCharts() {
    var dataEl = document.getElementById("analytics-chart-data");
    if (!dataEl || typeof Chart === "undefined") return;

    var data;
    try {
      data = JSON.parse(dataEl.textContent);
    } catch (err) {
      return;
    }

    destroyCharts();
    window.__analyticsCharts = {};
    var colors = palette();

    var hourlyEl = document.getElementById("chart-hourly-replies");
    if (hourlyEl) {
      window.__analyticsCharts.hourly = new Chart(hourlyEl, {
        type: "bar",
        data: {
          labels: data.hourly_replies.map(function (p) { return p.label; }),
          datasets: [
            {
              label: "Replies",
              data: data.hourly_replies.map(function (p) { return p.value; }),
              backgroundColor: colors.blue,
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 24,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: axisScales(colors),
        },
      });
    }

    var dailyEl = document.getElementById("chart-daily-posts");
    if (dailyEl) {
      window.__analyticsCharts.daily = new Chart(dailyEl, {
        type: "bar",
        data: {
          labels: data.daily_posts.map(function (p) { return p.date; }),
          datasets: [
            {
              label: "Posts",
              data: data.daily_posts.map(function (p) { return p.value; }),
              backgroundColor: colors.blue,
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 24,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: axisScales(colors),
        },
      });
    }

    var throughputEl = document.getElementById("chart-queue-throughput");
    if (throughputEl) {
      window.__analyticsCharts.throughput = new Chart(throughputEl, {
        type: "bar",
        data: {
          labels: data.queue_throughput.map(function (p) { return p.date; }),
          datasets: [
            {
              label: "Completed",
              data: data.queue_throughput.map(function (p) { return p.completed; }),
              backgroundColor: colors.good,
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 20,
            },
            {
              label: "Failed",
              data: data.queue_throughput.map(function (p) { return p.failed; }),
              backgroundColor: colors.critical,
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 20,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: true, labels: { color: colors.text } } },
          scales: axisScales(colors),
        },
      });
    }

    var tokenEl = document.getElementById("chart-claude-token-usage");
    if (tokenEl) {
      window.__analyticsCharts.tokens = new Chart(tokenEl, {
        type: "bar",
        data: {
          labels: data.claude_token_usage.map(function (p) { return p.date; }),
          datasets: [
            {
              label: "Prompt tokens",
              data: data.claude_token_usage.map(function (p) { return p.prompt_tokens; }),
              backgroundColor: colors.blue,
              stack: "tokens",
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 24,
            },
            {
              label: "Completion tokens",
              data: data.claude_token_usage.map(function (p) { return p.completion_tokens; }),
              backgroundColor: colors.orange,
              stack: "tokens",
              borderRadius: 4,
              borderSkipped: "bottom",
              maxBarThickness: 24,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: true, labels: { color: colors.text } } },
          scales: {
            x: { stacked: true, grid: { display: false }, ticks: { color: colors.text }, border: { color: colors.axis } },
            y: {
              stacked: true,
              beginAtZero: true,
              grid: { color: colors.grid, drawTicks: false },
              ticks: { color: colors.text, precision: 0 },
              border: { display: false },
            },
          },
        },
      });
    }
  }

  document.body.addEventListener("htmx:afterSwap", function (evt) {
    if (evt.detail.target && evt.detail.target.id === "analytics-container") {
      renderCharts();
    }
  });

  var themeToggle = document.getElementById("themeToggle");
  if (themeToggle) {
    // theme.js flips data-bs-theme synchronously in its own listener registered first;
    // defer so getComputedStyle/getAttribute already reflect the new theme.
    themeToggle.addEventListener("click", function () {
      setTimeout(renderCharts, 0);
    });
  }

  renderCharts();
})();
