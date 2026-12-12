# -*- coding: utf-8 -*-
"""
ruby 排版：把"带注音的一行"算成"每一块画在哪、用多大字号"。

为什么单独一个模块：
排版是纯计算，和"怎么画"（QPainter）无关。分开以后可以单独测、
以后换渲染方式（比如换成 Direct2D）也不用重写这部分。

这里不直接依赖 Qt：测量文字宽度的任务通过 measure 函数传进来，
调用方用 Qt 的字体度量实现，这样布局代码更好测。
"""

from dataclasses import dataclass

# 注音字号 = 正文的 55%（需求文档 v2 的排版规范）
RUBY_RATIO = 0.55
# 注音太宽时缩到正文的 45%
RUBY_RATIO_SHRUNK = 0.45
# 注音宽度超过基字宽度的这个倍数，就触发缩小
RUBY_WIDTH_LIMIT = 1.5
# 每个注音块之间留一点缝，避免两段假名贴在一起看不清
UNIT_GAP_RATIO = 0.06
# 歌词行与行之间额外留的空隙（正文字号的 7.5%）。
# 最早是 30%，用户两次要求压缩，现在约为原值的四分之一（当前字号下约 4px）。
LINE_GAP_RATIO = 0.075


def line_gap(base_px: int) -> float:
    """两行歌词之间的空隙。"""
    return base_px * LINE_GAP_RATIO


@dataclass
class PlacedUnit:
    """一个已经算好位置的显示单元。"""
    row: int          # 第几行（0 开始，超宽换行时 +1）
    x: float          # 相对这一行左边缘的横坐标
    base: str         # 基字
    ruby: str         # 注音（可能为空）
    base_px: int      # 基字字号（像素）
    ruby_px: int      # 注音字号（像素，可能被缩小）
    base_w: float     # 基字宽度
    ruby_w: float     # 注音宽度
    # 纠错用的"整词"信息：点这一小块就能定位到「君」「走り出す」这样的整词。
    # 排版本身不需要它们，但要原样带过去，覆盖层才能算出右键命中区域。
    word: str = ""
    word_reading: str = ""
    # 这个词在本行是第几次出现（从 0 开始），用于"只改这一处"的读音纠错
    word_occ: int = 0


def row_height(base_px: int, ruby_px: int, base_h: float = None,
               ruby_h: float = None) -> float:
    """一行（含上方注音）需要占多高。

    公式固定为：正文行高 + 注音实际行高 + 行间空隙。
    base_h / ruby_h 传实际字体度量；不传时按字号估算（只给不方便取度量的地方兜底）。
    """
    if base_h is None:
        base_h = base_px * 1.15
    if ruby_h is None:
        ruby_h = ruby_px * 1.05
    return base_h + ruby_h + line_gap(base_px)


def _is_kanji_char(ch: str) -> bool:
    """是不是汉字（含「々」）。排版判断用，不依赖 furigana。"""
    return ("\u4e00" <= ch <= "\u9fff") or ch == "々"


def _is_kana_char(ch: str) -> bool:
    """是不是假名（平假名/片假名/长音符）。"""
    return "\u3040" <= ch <= "\u30ff"


def _is_mark_like(base: str) -> bool:
    """这一块是不是"数字/标点/图形"：没有汉字、没有假名、不是空白。

    这类字符本身很窄，注音（比如 "one"）往往比它宽很多，
    居中后会向左溢出，容易和左边汉字的注音撞在一起，需要单独让位。
    """
    if not base or not base.strip():
        return False
    return not any(_is_kanji_char(ch) or _is_kana_char(ch) for ch in base)


def layout_pieces(pieces, base_px: int, ruby_px: int, max_width: float, measure) -> list:
    """把一行注音块排成**一行**，返回 PlacedUnit 列表。

    注意：这里**永远不换行**（用户明确要求）。超宽时由覆盖层做横向平移，
    折行会挤占下一槽的位置，正是之前两行重叠的根源。

    参数：
        pieces    : furigana.RubyPiece 列表
        base_px   : 正文字号（像素）
        ruby_px   : 注音字号（像素）
        max_width : 这一行最多能画多宽（像素）。保留参数是为了接口稳定，
                    不再用来折行；是否溢出由调用方用 x+unit_w 判断。
        measure   : 函数 (文字, 字号像素) -> 宽度
    """
    placed = []
    x = 0.0
    gap = base_px * UNIT_GAP_RATIO
    # 上一个单元的"视觉右边界"（基字和注音里更靠右的那条边）
    prev_right = 0.0

    for piece in pieces:
        base_w = measure(piece.base, base_px)
        # 注音字号可以按块缩放（英文注音统一 0.8，见 furigana.normalize_display_reading）
        scale = getattr(piece, "ruby_scale", 1.0) or 1.0
        piece_ruby_px = max(8, int(round(ruby_px * scale)))
        ruby_w = 0.0

        if piece.ruby:
            ruby_w = measure(piece.ruby, piece_ruby_px)
            # 假名比汉字宽很多时会把整体撑开，难看；先缩字号试试
            if ruby_w > base_w * RUBY_WIDTH_LIMIT:
                piece_ruby_px = max(8, int(base_px * RUBY_RATIO_SHRUNK))
                ruby_w = measure(piece.ruby, piece_ruby_px)

        # ---- 数字/标点/图形的注音防撞 ----
        # 这类字很窄，注音居中后向左溢出；如果压到上一块的注音，
        # 先再缩一档注音字号，仍然压着就把这一块整体右移，给注音让出空间。
        # 只在"标点类"块上做，普通汉字的排版保持原样不受影响。
        if piece.ruby and _is_mark_like(piece.base) and prev_right > 0:
            clearance = base_px * 0.08
            left = x + (base_w - ruby_w) / 2
            if left < prev_right + clearance:
                if ruby_w > base_w and piece_ruby_px > 8:
                    smaller = max(8, int(piece_ruby_px * 0.85))
                    if smaller < piece_ruby_px:
                        piece_ruby_px = smaller
                        ruby_w = measure(piece.ruby, piece_ruby_px)
                        left = x + (base_w - ruby_w) / 2
                if left < prev_right + clearance:
                    x += (prev_right + clearance) - left

        # 单元宽度取"基字"和"注音"里较宽的那个，保证注音不会压到旁边的字
        unit_w = max(base_w, ruby_w)

        placed.append(PlacedUnit(
            row=0, x=x,
            base=piece.base, ruby=piece.ruby,
            base_px=base_px, ruby_px=piece_ruby_px,
            base_w=base_w, ruby_w=ruby_w,
            word=getattr(piece, "word", ""),
            word_reading=getattr(piece, "word_reading", ""),
            word_occ=getattr(piece, "word_occ", 0),
        ))

        # 视觉右边界：基字右缘 与 居中注音右缘 取较大值
        ruby_right = x + (base_w + ruby_w) / 2
        prev_right = max(x + base_w, ruby_right)

        # 空白字符本身有宽度，不再额外加缝
        x += unit_w + (0 if piece.base.isspace() else gap)

    return placed


def total_rows(placed) -> int:
    """排完以后一共占了几行。"""
    return (max(p.row for p in placed) + 1) if placed else 0
