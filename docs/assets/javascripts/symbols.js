(function () {
  "use strict";

  var input = document.getElementById("symbol-query");
  var meta = document.getElementById("symbol-meta");
  var results = document.getElementById("symbol-results");
  if (!input || !meta || !results) return;

  var basePath = (function () {
    var path = window.location.pathname.replace(/software\/symbols\/?$/, "");
    return path.slice(-1) === "/" ? path : path + "/";
  })();

  var samples = [
    "build_skill_assembly",
    "FieldRobotPose",
    "WorldState",
    "vision_pose",
    "positions.py",
  ];

  var symbols = [];
  var pageCount = 0;
  var pageSize = 20;
  var query = "";
  var timer = null;

  function esc(value) {
    return String(value).replace(/[&<>"']/g, function (ch) {
      return {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      }[ch];
    });
  }

  function mark(name, term) {
    if (!term) return esc(name);
    var index = name.toLowerCase().indexOf(term.toLowerCase());
    if (index < 0) return esc(name);
    return (
      esc(name.slice(0, index)) +
      "<mark>" +
      esc(name.slice(index, index + term.length)) +
      "</mark>" +
      esc(name.slice(index + term.length))
    );
  }

  function score(name, term) {
    var lower = name.toLowerCase();
    if (lower === term) return 100;
    if (lower.indexOf(term) === 0) return 80;
    var parts = lower.split(/[._/\-]/);
    for (var i = 0; i < parts.length; i += 1) {
      if (parts[i].indexOf(term) === 0) return 60;
    }
    if (lower.indexOf(term) >= 0) return 40;
    return 0;
  }

  function linkFor(entry) {
    var href = basePath + entry.url;
    if (entry.anchor) href += "#" + encodeURIComponent(entry.anchor);
    return href;
  }

  function renderEntry(entry) {
    var where = esc(entry.page);
    if (entry.section) {
      where += '<span class="symbol-section"> › ' + esc(entry.section) + "</span>";
    }
    var snippetText = (entry.snippet || "").trim();
    var snippet =
      snippetText.length >= 20
        ? '<p class="symbol-snippet">…' + esc(snippetText) + "</p>"
        : "";
    return '<li><a href="' + esc(linkFor(entry)) + '">' + where + "</a>" + snippet + "</li>";
  }

  function renderSymbol(symbol, term) {
    var shown = symbol.entries.slice(0, 8);
    var extra = symbol.entries.length - shown.length;
    var more = extra > 0 ? '<p class="symbol-more-hint">另有 ' + extra + " 处提及未列出</p>" : "";
    var api = symbol.api
      ? '<a class="symbol-api-link" href="' + esc(basePath + symbol.api) + '">说明页 →</a>'
      : "";
    return (
      '<article class="symbol-row">' +
        '<div class="symbol-row__head">' +
          '<code class="symbol-name">' + mark(symbol.name, term) + "</code>" +
          '<span class="symbol-kind">' + esc(symbol.kind) + "</span>" +
          api +
          '<span class="symbol-count">' + symbol.entries.length + " 处</span>" +
        "</div>" +
        '<ul class="symbol-links">' + shown.map(renderEntry).join("") + "</ul>" +
        more +
      "</article>"
    );
  }

  function emptyState() {
    var chips = samples
      .map(function (name) {
        return '<button type="button" data-symbol="' + esc(name) + '">' + esc(name) + "</button>";
      })
      .join("");
    results.innerHTML =
      '<p class="symbol-empty">输入关键词开始查找。索引只收录本站文档中出现过的函数、类、常量与文件名。</p>' +
      '<div class="symbol-chips">' + chips + "</div>";
    results.querySelectorAll("button[data-symbol]").forEach(function (button) {
      button.addEventListener("click", function () {
        input.value = button.getAttribute("data-symbol");
        update(true);
        input.focus();
      });
    });
  }

  function update(force) {
    var term = input.value.trim();
    if (!force && term === query) return;
    query = term;
    pageSize = 20;

    if (!symbols.length) {
      meta.textContent = "索引为空：构建时未在文档中发现可索引的符号。";
      results.innerHTML = "";
      return;
    }
    if (!query) {
      meta.textContent =
        "共收录 " + symbols.length + " 个符号，来自 " + pageCount + " 个页面。";
      emptyState();
      return;
    }

    var lower = query.toLowerCase();
    var matches = [];
    symbols.forEach(function (symbol) {
      var value = score(symbol.name, lower);
      if (value > 0) matches.push({ symbol: symbol, value: value });
    });
    matches.sort(function (a, b) {
      if (b.value !== a.value) return b.value - a.value;
      if (a.symbol.name.length !== b.symbol.name.length) {
        return a.symbol.name.length - b.symbol.name.length;
      }
      return a.symbol.name.localeCompare(b.symbol.name);
    });

    if (matches.length === 0) {
      meta.textContent = "没有找到与“" + query + "”匹配的符号。";
    } else {
      var mentions = matches.reduce(function (total, item) {
        return total + item.symbol.entries.length;
      }, 0);
      meta.textContent =
        "找到 " + matches.length + " 个符号，共 " + mentions + " 处提及。";
    }

    if (!matches.length) {
      results.innerHTML =
        '<p class="symbol-empty">可以试试函数名的一部分（如 <code>skill_assembly</code>）、类名（<code>WorldState</code>）或文件名（<code>positions.py</code>）。</p>';
      return;
    }

    var visible = matches.slice(0, pageSize);
    results.innerHTML = visible
      .map(function (item) {
        return renderSymbol(item.symbol, lower);
      })
      .join("");

    if (matches.length > pageSize) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "symbol-load-more";
      button.textContent = "显示更多（还有 " + (matches.length - pageSize) + " 个）";
      button.addEventListener("click", function () {
        pageSize += 20;
        update(true);
      });
      results.appendChild(button);
    }
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(function () {
      update(false);
    }, 80);
  }

  input.addEventListener("input", schedule);
  input.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      input.value = "";
      update(true);
    }
  });

  document.addEventListener("keydown", function (event) {
    var tag = (event.target.tagName || "").toLowerCase();
    if (event.key === "/" && tag !== "input" && tag !== "textarea") {
      event.preventDefault();
      input.focus();
    }
  });

  var params = new URLSearchParams(window.location.search);
  if (params.get("q")) {
    input.value = params.get("q");
    update(true);
  } else {
    update(true);
  }

  fetch("./symbols.json", { cache: "no-cache" })
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(function (data) {
      symbols = Array.isArray(data.symbols) ? data.symbols : [];
      pageCount = data.page_count || 0;
      update(true);
    })
    .catch(function (error) {
      meta.textContent = "索引加载失败：" + error.message;
      results.innerHTML = "";
    });
})();
