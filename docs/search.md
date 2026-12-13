# 搜索

<p class="wiki-search-hint">支持中文、英文、文件名与函数名。索引在构建时生成，覆盖 Software 与团队知识库的全部页面。</p>

想按函数名精确定位？用[函数索引](software/symbols.md)，例如 `FieldRobotPose`、`build_skill_assembly`、`positions.py`。想看单个函数的签名和说明，去 [API 参考](../api/generated/)。

<link rel="stylesheet" href="../pagefind/pagefind-ui.css">

<div id="search" class="wiki-search" data-pagefind-ignore></div>

<script src="../pagefind/pagefind-ui.js"></script>
<script>
  (function () {
    if (!window.PagefindUI) {
      document.getElementById("search").innerHTML =
        '<p class="wiki-search-missing">搜索索引尚未生成。本地预览请先运行 pagefind 构建索引。</p>';
      return;
    }
    // 从当前 URL 推导站点根：本地为 "/"，GitHub Pages 项目页为 "/SoccerVisonWiki/"。
    var basePath = window.location.pathname.replace(/search\/?$/, "");
    if (basePath.slice(-1) !== "/") basePath += "/";
    new PagefindUI({
      element: "#search",
      bundlePath: basePath + "pagefind/",
      showSubResults: true,
      showImages: false,
      resetStyles: false,
      translations: {
        placeholder: "搜索文档",
        clear_search: "清空",
        load_more: "加载更多结果",
        search_label: "搜索本站",
        filters_label: "筛选",
        zero_results: "没有找到与 [SEARCH_TERM] 相关的内容",
        many_results: "找到 [COUNT] 条与 [SEARCH_TERM] 相关的内容",
        one_result: "找到 [COUNT] 条与 [SEARCH_TERM] 相关的内容",
        alt_search: "没有找到 [SEARCH_TERM]，改为显示 [DIFFERENT_TERM] 的结果",
        search_suggestion: "没有找到 [SEARCH_TERM]，可以试试以下关键词：",
        searching: "正在搜索 [SEARCH_TERM]…"
      }
    });
  })();
</script>
