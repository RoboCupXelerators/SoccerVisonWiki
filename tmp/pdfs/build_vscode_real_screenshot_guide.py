from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


ROOT = Path(__file__).resolve().parents[2]
SCREEN_DIR = ROOT / "tmp/pdfs/vscode_real_screens"
OUT = ROOT / "output/pdf/VSCode_远程连接与Git管理新人演示.pdf"

FONT = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
FONT_BOLD = FONT
pdfmetrics.registerFont(TTFont("ArialUnicode", FONT))
pdfmetrics.registerFont(TTFont("ArialUnicode-Bold", FONT_BOLD))

PAGE_W, PAGE_H = A4
MARGIN_X = 16 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X
INK = colors.HexColor("#182230")
MUTED = colors.HexColor("#586779")
BLUE = colors.HexColor("#1B73E8")
PALE_BLUE = colors.HexColor("#EAF3FF")
PALE_GRAY = colors.HexColor("#F4F7FA")
LINE = colors.HexColor("#D7E0EA")


styles = getSampleStyleSheet()
styles.add(ParagraphStyle(
    name="CoverTitle", fontName="ArialUnicode", fontSize=25,
    leading=33, textColor=INK, alignment=TA_CENTER, spaceAfter=7 * mm,
))
styles.add(ParagraphStyle(
    name="CoverSub", fontName="ArialUnicode", fontSize=12.5,
    leading=20, textColor=MUTED, alignment=TA_CENTER,
))
styles.add(ParagraphStyle(
    name="H1CN", fontName="ArialUnicode", fontSize=19,
    leading=25, textColor=INK, spaceAfter=4 * mm,
))
styles.add(ParagraphStyle(
    name="H2CN", fontName="ArialUnicode", fontSize=12.5,
    leading=18, textColor=BLUE, spaceBefore=2 * mm, spaceAfter=2 * mm,
))
styles.add(ParagraphStyle(
    name="BodyCN", fontName="ArialUnicode", fontSize=9.6,
    leading=15, textColor=INK, spaceAfter=2.5 * mm,
))
styles.add(ParagraphStyle(
    name="SmallCN", fontName="ArialUnicode", fontSize=8.2,
    leading=12, textColor=MUTED, spaceAfter=1.5 * mm,
))
styles.add(ParagraphStyle(
    name="Caption", fontName="ArialUnicode", fontSize=8.2,
    leading=12, textColor=MUTED, alignment=TA_CENTER, spaceBefore=2 * mm,
))
styles.add(ParagraphStyle(
    name="Step", fontName="ArialUnicode", fontSize=10,
    leading=16, textColor=INK, leftIndent=4 * mm, firstLineIndent=-4 * mm,
    spaceAfter=1.8 * mm,
))
styles.add(ParagraphStyle(
    name="CodeCN", fontName="ArialUnicode", fontSize=10,
    leading=16, textColor=colors.HexColor("#17324D"), leftIndent=4 * mm,
    rightIndent=4 * mm, spaceBefore=1 * mm, spaceAfter=1 * mm,
))
styles.add(ParagraphStyle(
    name="CodeBlockCN", fontName="Courier", fontSize=8.6,
    leading=13, textColor=colors.HexColor("#17324D"),
    spaceBefore=0, spaceAfter=0,
))


def p(text, style="BodyCN"):
    return Paragraph(text, styles[style])


def image(path, max_w=CONTENT_W, max_h=170 * mm):
    from PIL import Image as PILImage

    with PILImage.open(path) as im:
        w, h = im.size
    scale = min(max_w / w, max_h / h)
    return Image(str(path), width=w * scale, height=h * scale)


def callout(title, body, fill=PALE_BLUE):
    data = [[p(f"<b>{title}</b>", "H2CN"), p(body, "SmallCN")]]
    t = Table(data, colWidths=[38 * mm, CONTENT_W - 38 * mm], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fill),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2 * mm),
    ]))
    return t


def code_block(text, width=CONTENT_W):
    """Render a command as a visibly separate, copyable-looking code block."""
    code = Paragraph(escape(text), styles["CodeBlockCN"])
    t = Table([[code]], colWidths=[width], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F3F6FA")),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#B8C6D6")),
        ("LINEBEFORE", (0, 0), (0, -1), 3, BLUE),
        ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 3 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3 * mm),
    ]))
    return t


def numbered(n, text):
    return p(f"<b>{n}.</b> {text}", "Step")


def footer(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(LINE)
    canvas.setLineWidth(0.5)
    canvas.line(MARGIN_X, 12 * mm, PAGE_W - MARGIN_X, 12 * mm)
    canvas.setFont("ArialUnicode", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(MARGIN_X, 7 * mm, "SoccerVisonWiki · VS Code 远程连接与 Git 管理")
    canvas.drawRightString(PAGE_W - MARGIN_X, 7 * mm, f"{doc.page}")
    canvas.restoreState()


def build():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    not_installed = SCREEN_DIR / "01-remote-ssh-not-installed-window.png"
    installed = SCREEN_DIR / "02-remote-ssh-installed-window.png"
    git = SCREEN_DIR / "03-git-source-control-window.png"
    remote_explorer = SCREEN_DIR / "04-remote-explorer-plus-linux-flow.png"
    terminal = SCREEN_DIR / "05-vscode-terminal-input-window.png"
    for required in (not_installed, installed, remote_explorer, terminal, git):
        if not required.exists():
            raise FileNotFoundError(required)

    doc = SimpleDocTemplate(
        str(OUT), pagesize=A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X,
        topMargin=15 * mm, bottomMargin=17 * mm,
        title="VS Code 远程连接与 Git 管理新人演示",
        author="SoccerVisonWiki",
    )
    story = []

    # Cover
    story += [Spacer(1, 25 * mm), p("VS Code 远程连接与 Git 管理", "CoverTitle")]
    story += [p("给新同学的真实界面操作手册", "CoverSub"), Spacer(1, 12 * mm)]
    story += [callout("本手册怎么用", "文中的界面全部来自本机 VS Code 的实际窗口截图，不使用示意图。跟着编号操作即可。", PALE_BLUE)]
    story += [Spacer(1, 10 * mm)]
    story += [p("适用场景：通过 SSH 连接机器人，打开 ~/Software/，运行策略或诊断面板，并用 VS Code 的源代码管理完成日常 Git 操作。", "BodyCN")]
    story += [p("密码请询问学长；不要把密码写进文档、脚本、截图或 Git 提交。", "BodyCN")]
    story += [Spacer(1, 18 * mm)]
    story += [callout("机器别名", "skemma · eleos · philia · neikos", colors.HexColor("#F0F8EF"))]
    story += [PageBreak()]

    # Page 2: install
    story += [p("1  安装 Remote - SSH", "H1CN")]
    story += [p("先确认 VS Code 已安装，再在扩展市场中搜索 Microsoft 发布的 Remote - SSH。", "BodyCN")]
    story += [image(not_installed, max_w=CONTENT_W, max_h=172 * mm), p("真实截图：扩展未安装时，右侧和左侧结果都会显示“安装”。", "Caption")]
    story += [Spacer(1, 3 * mm)]
    story += [numbered(1, "点击左侧活动栏的“扩展”（四格图标）。")]
    story += [numbered(2, "在搜索框输入 <b>Remote - SSH</b>，选择发布者为 <b>Microsoft</b> 的结果。")]
    story += [numbered(3, "点击“安装”。安装完成后，这个按钮会变成“卸载”，说明插件已经进入本机 VS Code。")]
    story += [callout("如果搜索不到", "检查网络，或请学长提供可用的 VS Code 扩展安装包；不要安装名称相近但发布者不明的插件。", colors.HexColor("#FFF8E8"))]
    story += [PageBreak()]

    # Page 3: Remote Explorer plus flow
    story += [p("2  通过 Remote Explorer 添加 SSH 主机", "H1CN")]
    story += [p("连接入口使用 Remote - SSH 插件页面提供的 Remote Explorer。先点击 SSH 行右侧的加号，再按提示选择远程平台。", "BodyCN")]
    story += [image(remote_explorer, max_w=CONTENT_W, max_h=124 * mm), p("真实截图：远程资源管理器中展开 SSH 后，右侧可见“新建远程”加号操作。", "Caption")]
    story += [Spacer(1, 2 * mm)]
    story += [numbered(1, "点击左侧活动栏的“远程资源管理器”，在下拉菜单中选择 <b>远程(隧道/SSH)</b>，展开 <b>SSH</b>。")]
    story += [numbered(2, "点击 SSH 行右侧的 <b>+</b>（“新建远程”），输入 <b>ssh nvidia@skemma.local</b>，并选择保存到 VS Code 建议的 SSH 配置文件。")]
    story += [numbered(3, "Windows 首次连接时出现“选择远程平台”提示，选择 <b>Linux</b>。Jetson Nano 运行的是 Linux；不要选择 Windows。")]
    story += [numbered(4, "回到 SSH 主机列表，点击 <b>skemma.local</b>，选择在当前窗口或新窗口连接；第一次连接接受主机指纹。")]
    story += [numbered(5, "出现密码提示时，<b>询问学长</b>；连接完成后用 File → Open Folder 打开 <b>~/Software/</b>。")]
    story += [callout("四个别名", "团队约定的别名只有：<b>skemma</b>、<b>eleos</b>、<b>philia</b>、<b>neikos</b>。没有别名时可直接使用 <b>ssh nvidia@skemma.local</b>。", PALE_BLUE)]
    story += [PageBreak()]

    # Page 4: Windows passwordless SSH
    story += [p("3  Windows 配置免密登录", "H1CN")]
    story += [p("Windows 不使用 Linux/macOS 的 <b>ssh-copy-id</b>。第一次仍需用密码登录一次，把 Windows 本机的公钥追加到 Jetson 的 authorized_keys；之后 VS Code 和 PowerShell 都可以免密连接。", "BodyCN")]
    story += [callout("先确认", "下面命令在 Windows PowerShell 中执行。若没有 <b>ssh</b> 或 <b>ssh-keygen</b>，请先让学长协助启用 Windows 自带的 OpenSSH Client。密码只在首次输入时使用，不要写进命令。", colors.HexColor("#FFF8E8"))]
    story += [Spacer(1, 4 * mm)]
    story += [p("第 1 步：生成密钥（已有 id_ed25519 可跳过）", "H2CN")]
    story += [code_block("ssh-keygen -t ed25519")]
    story += [p("一路按回车使用默认路径；如果询问口令短语，可按团队要求设置，或向学长确认。", "SmallCN")]
    story += [p("第 2 步：用 Windows PowerShell 追加公钥", "H2CN")]
    story += [code_block('Get-Content $env:USERPROFILE\\.ssh\\id_ed25519.pub | ssh nvidia@skemma.local "umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys"')]
    story += [p("这条命令会要求输入一次 Jetson 密码；执行成功后不会显示“复制完成”的大提示，这是正常的。", "SmallCN")]
    story += [p("第 3 步：测试免密", "H2CN")]
    story += [code_block("ssh nvidia@skemma.local")]
    story += [p("如果直接进入 Jetson shell，说明免密配置成功。之后在 Remote Explorer 中点击主机时，通常也不会再要求输入登录密码。", "SmallCN")]
    story += [callout("安全提醒", "不要把 <b>id_ed25519</b> 私钥发给任何人；只保留在自己的 Windows 用户目录中。公钥文件可以用于配置，但也不要提交到 Git。", PALE_BLUE)]
    story += [PageBreak()]

    # Page 5: terminal location
    story += [p("4  代码块应该在哪里输入？", "H1CN")]
    story += [p("下面所有灰色代码块都输入到“连接成功后的 VS Code 集成终端”里。不要把命令粘贴到浏览器地址栏、Python 文件、聊天框或 VS Code 的搜索框。", "BodyCN")]
    story += [image(terminal, max_w=CONTENT_W, max_h=111 * mm), p("真实截图：VS Code 窗口下方的黑色区域就是终端；命令在带有 <b>%</b> 的那一行输入。", "Caption")]
    story += [Spacer(1, 3 * mm)]
    story += [callout("你要找的位置", "先通过 Remote Explorer 连接机器人。连接成功后，看 VS Code 左下角是否显示 SSH 主机；再按 <b>⌘J</b>（Windows/Linux 通常是 <b>Ctrl+J</b>）打开底部面板，并点击“终端”。", PALE_BLUE)]
    story += [Spacer(1, 3 * mm)]
    story += [numbered(1, "确认左下角显示目标主机，例如 <b>SSH: skemma</b>；如果没有 SSH 标记，先回到第 2 节连接。")]
    story += [numbered(2, "点击底部的“终端”标签。黑色区域出现后，点击最后一行命令提示符的右侧。")]
    story += [numbered(3, "每次只复制一个灰色代码块，粘贴到终端，按回车；等待这一条执行结束后，再输入下一条。")]
    story += [callout("不要双击代码块", "代码块是要复制到终端执行的命令，不是要保存成文件，也不是让你在浏览器里搜索的文字。", colors.HexColor("#FFF8E8"))]
    story += [PageBreak()]

    # Page 6: daily operation
    story += [p("5  在终端运行 Software 下的程序", "H1CN")]
    story += [p("这一页的代码块全部输入上一页截图所示的 VS Code 集成终端。每条命令执行完成后，再继续下一条。", "BodyCN")]
    story += [callout("先确认目标机器", "运行前必须确认 VS Code 左下角显示的是目标 SSH 主机，并且当前目录已经是 <b>~/Software/</b>。不确定时先停下来询问学长。", colors.HexColor("#F0F8EF"))]
    story += [Spacer(1, 3 * mm)]
    story += [p("A. 首次部署：只需要做一次", "H2CN")]
    story += [code_block("bash scripts/setup_env_auto.sh")]
    story += [p("把这一条粘贴到 VS Code 集成终端，按回车，等待脚本完成。仓库已经提供一键部署脚本，不要自己拆成很多手动安装命令。", "SmallCN")]
    story += [p("B. 每次开始工作：激活虚拟环境", "H2CN")]
    story += [code_block("source venv/bin/activate")]
    story += [p("看到终端提示符前出现 <b>(venv)</b> 或类似环境标记，再继续运行策略或诊断面板。", "SmallCN")]
    story += [p("C. 运行策略", "H2CN")]
    story += [p("在对应策略目录中按照项目 README 启动；优先使用 Software 下已有的一键脚本。策略启动后不要随意关闭终端窗口。", "BodyCN")]
    story += [p("D. 打开诊断面板", "H2CN")]
    story += [code_block("python src/control_panel.py")]
    story += [p("保持这条命令运行，再打开浏览器，把下面地址输入浏览器地址栏（不是终端）：", "SmallCN")]
    story += [code_block("http://skemma.local:8080")]
    story += [callout("停止与断开", "完成工作后先按项目说明停止策略，再关闭 VS Code 远程窗口或在左下角 Remote 状态菜单中选择关闭远程连接。不要直接关电或强制终止正在运行的比赛程序。", colors.HexColor("#FFF8E8"))]
    story += [PageBreak()]

    # Page 7: Git
    story += [p("6  使用 VS Code 的 Git 管理", "H1CN")]
    story += [p("打开仓库后，点击左侧活动栏的“源代码管理”。下面是真实的 VS Code Git 窗口截图。", "BodyCN")]
    story += [image(git, max_w=CONTENT_W, max_h=136 * mm), p("真实截图：源代码管理面板显示 2 个更改，notes.md 为未跟踪，strategy.py 为已修改。", "Caption")]
    story += [Spacer(1, 2 * mm)]
    story += [numbered(1, "先阅读文件差异，确认没有把密码、日志、缓存或生成物放进去。")]
    story += [numbered(2, "点击文件旁的 <b>+</b> 暂存；也可以暂存全部，但要先看清文件列表。")]
    story += [numbered(3, "在提交信息框写清楚本次改动，例如“修复连接面板启动问题”，点击提交。")]
    story += [numbered(4, "确认分支和远程仓库无误后，再点击同步/推送。发布或合并前让队友复核。")]
    story += [callout("小心这几个状态", "<b>U</b> = 未跟踪文件；<b>M</b> = 已修改；蓝色数字表示当前待处理更改数量。看到陌生文件时先不要提交。", colors.HexColor("#FFF8E8"))]
    story += [PageBreak()]

    # Page 8: checklist
    story += [p("7  新人上手清单", "H1CN")]
    checklist = [
        "VS Code 已安装，Remote - SSH 发布者是 Microsoft。",
        "知道本次要连接的机器：skemma / eleos / philia / neikos。",
        "密码已向学长确认，且没有写入脚本、截图或仓库。",
        "连接后打开 ~/Software/，使用仓库现成的一键部署脚本。",
        "运行前已激活 venv，并确认当前主机就是目标机器。",
        "Git 提交前已检查差异和文件列表，提交后再推送。",
    ]
    for i, item in enumerate(checklist, 1):
        story += [p(f"☐  {item}", "BodyCN")]
    story += [Spacer(1, 7 * mm)]
    story += [callout("遇到问题怎么求助", "把机器别名、VS Code 左下角连接状态、报错文字和复现步骤发给学长；不要发密码、私钥或包含敏感信息的完整日志。", PALE_BLUE)]
    story += [Spacer(1, 10 * mm)]
    story += [p("参考文档", "H2CN")]
    story += [p("VS Code Remote - SSH：<font color='#1B73E8'>https://code.visualstudio.com/docs/remote/ssh</font><br/>VS Code Source Control：<font color='#1B73E8'>https://code.visualstudio.com/docs/sourcecontrol/overview</font><br/>VS Code Git 快速开始：<font color='#1B73E8'>https://code.visualstudio.com/docs/sourcecontrol/quickstart</font>", "SmallCN")]
    story += [Spacer(1, 4 * mm), p("文档版本：2026-09-19", "SmallCN")]

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(OUT)


if __name__ == "__main__":
    build()
