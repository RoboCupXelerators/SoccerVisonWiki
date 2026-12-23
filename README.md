# Xelerators Software Wiki

RoboCup 加速器战队 **Software** 仓库的 GitHub Pages 知识库，同时收编团队原有的机械、视觉、编程与赛季资料。

**站点地址：<https://robocupxelerators.github.io/SoccerVisonWiki/>**

## 这个仓库放什么

| 目录 | 内容 |
| --- | --- |
| `docs/software/` | Software 主线：快速开始、五层架构、感知/控制/技能/策略/MLP 5.3、**策略追踪与函数时间线**、托管运行时、速度曲线、**参数曲线路径点 FollowExpression（philia 分支）**、通信、调试、测试、运维与版本记录 |
| `docs/team/` | 团队知识库：机械/视觉/编程进阶、架构分析、赛季日志、规范、指南、AprilTag 工具与带注释源码 |
| `docs/assets/` | 站点样式 |
| `docs/search.md` | Pagefind 搜索页 |
| `docs/software/symbols.md` | 函数/类/常量/文件名索引页（构建时自动生成 `symbols.json`） |
| `hooks/symbol_index.py` | MkDocs post-build hook：扫描渲染后的 HTML 生成符号索引 |
| `docs/api/api_data.json` | 从 Software 源码生成的函数/类元数据（签名、docstring、源码位置、文档提及） |
| `tools/build_api_data.py` | 解析 Software 源码并更新 `api_data.json` 的脚本 |
| `hooks/api_pages.py` | MkDocs pre-build hook：把 `api_data.json` 展开成每个函数/类一个页面 |
| `overrides/` | 覆盖 Material 的主题片段（搜索入口） |
| `mkdocs.yml` | MkDocs Material 配置（导航、主题、扩展） |

## 本地预览与构建

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-docs.txt
.venv/bin/mkdocs serve      # http://127.0.0.1:8000，搜索需先构建索引
.venv/bin/mkdocs build      # 输出到 site/
npx --yes pagefind@1.6.0 --site site --root-selector ".md-content__inner" --include-characters "_./-"
```

搜索使用 [Pagefind](https://pagefind.app/)：构建后生成 `site/pagefind/`，由 `docs/search.md` 加载。构建时会保留 `_`、`.`、`/` 等标识符字符，因此可以直接搜 `build_skill_assembly` 这类函数名。

「函数索引」页（`docs/software/symbols.md`）由 `hooks/symbol_index.py` 在构建时扫描渲染后的正文行内代码生成 `symbols.json`，收录函数名、类名、常量、接口和文件路径，支持前缀/子串过滤并跳转到对应小节；只索引文档里出现过的名字，不扫描源码本身。

「API 参考」页（`docs/api/generated/`）由 `tools/build_api_data.py` 从本地 Software 检出提取函数/类元数据，`hooks/api_pages.py` 在构建时生成每个符号一个页面：签名、参数、返回、异常、行为注意事项和调用骨架放在正文，文档引用默认折叠在页尾。更新源码后重新生成元数据：

```bash
python3 tools/build_api_data.py --software ../Software
```

`api_data.json` 需要提交；`docs/api/generated/` 是构建产物，不提交。`mkdocs serve` 不会自动生成索引；本地要验证搜索时，先 `mkdocs build` 再运行上面的 Pagefind 命令，然后 `python3 -m http.server --directory site`。

## 发布

推送到 `main` 后，GitHub Actions（`.github/workflows/pages.yml`）会构建并部署到 GitHub Pages。站点源文件只在 `docs/` 中维护；`site/` 为构建产物，不提交。

## 写作约定

- 面向队内新人和维护者，先讲“怎么做”，再讲“为什么”。
- 页面内链接使用相对 `.md` 路径，图片放到 `docs/assets/images/` 或 `docs/team/media/`。
- 代码路径、函数名、阈值尽量写成可核对的具体值；不确定的内容标注“待验证”。
- 新增页面后同步更新 `mkdocs.yml` 的 `nav`，避免出现无入口页面。
