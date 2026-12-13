# Xelerators Software Wiki

RoboCup 加速器战队 **Software** 仓库的 GitHub Pages 知识库，同时收编团队原有的机械、视觉、编程与赛季资料。

**站点地址：<https://robocupxelerators.github.io/SoccerVisonWiki/>**

## 这个仓库放什么

| 目录 | 内容 |
| --- | --- |
| `docs/software/` | Software 主线：快速开始、五层架构、感知/控制/技能/策略/MLP/通信、调试、测试、运维与版本记录 |
| `docs/team/` | 团队知识库：机械/视觉/编程进阶、架构分析、赛季日志、规范、指南、AprilTag 工具与带注释源码 |
| `docs/assets/` | 站点样式 |
| `docs/search.md` | Pagefind 搜索页 |
| `overrides/` | 覆盖 Material 的主题片段（搜索入口） |
| `mkdocs.yml` | MkDocs Material 配置（导航、主题、扩展） |

## 本地预览与构建

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-docs.txt
.venv/bin/mkdocs serve      # http://127.0.0.1:8000，搜索需先构建索引
.venv/bin/mkdocs build      # 输出到 site/
npx --yes pagefind@1.6.0 --site site --root-selector ".md-content__inner"
```

搜索使用 [Pagefind](https://pagefind.app/)：构建后生成 `site/pagefind/`，由 `docs/search.md` 加载。`mkdocs serve` 不会自动生成索引；本地要验证搜索时，先 `mkdocs build` 再运行上面的 Pagefind 命令，然后 `python3 -m http.server --directory site`。

## 发布

推送到 `main` 后，GitHub Actions（`.github/workflows/pages.yml`）会构建并部署到 GitHub Pages。站点源文件只在 `docs/` 中维护；`site/` 为构建产物，不提交。

## 写作约定

- 面向队内新人和维护者，先讲“怎么做”，再讲“为什么”。
- 页面内链接使用相对 `.md` 路径，图片放到 `docs/assets/images/` 或 `docs/team/media/`。
- 代码路径、函数名、阈值尽量写成可核对的具体值；不确定的内容标注“待验证”。
- 新增页面后同步更新 `mkdocs.yml` 的 `nav`，避免出现无入口页面。
