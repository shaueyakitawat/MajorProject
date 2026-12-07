import os
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.enum.shapes import MSO_SHAPE

def create_deck():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6] # Blank slide

    # Color Palette (Institutional Dark Slate / Quant Terminal)
    BG_DARK = RGBColor(15, 23, 42)        # Slate 900
    CARD_BG = RGBColor(30, 41, 59)        # Slate 800
    CARD_BORDER = RGBColor(51, 65, 85)    # Slate 700
    ACCENT_CYAN = RGBColor(56, 189, 248)  # Cyan 400
    ACCENT_BLUE = RGBColor(96, 165, 250)  # Blue 400
    ACCENT_GREEN = RGBColor(52, 211, 153) # Emerald 400
    ACCENT_AMBER = RGBColor(251, 191, 36) # Amber 400
    TEXT_MAIN = RGBColor(248, 250, 252)   # Slate 50
    TEXT_MUTED = RGBColor(148, 163, 184)  # Slate 400
    TEXT_DIM = RGBColor(100, 116, 139)    # Slate 500

    def add_slide_background(slide):
        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
        bg.fill.solid()
        bg.fill.fore_color.rgb = BG_DARK
        bg.line.fill.background()
        return bg

    def add_header(slide, category, title, subtitle=None):
        # Category Tag
        cat_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.4), Inches(11.7), Inches(0.3))
        tf = cat_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        p.text = category.upper()
        p.font.name = "Arial"
        p.font.size = Pt(10)
        p.font.bold = True
        p.font.color.rgb = ACCENT_CYAN

        # Title
        title_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.68), Inches(11.7), Inches(0.6))
        tf = title_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        p.text = title
        p.font.name = "Arial"
        p.font.size = Pt(22)
        p.font.bold = True
        p.font.color.rgb = TEXT_MAIN

        # Subtitle
        if subtitle:
            sub_box = slide.shapes.add_textbox(Inches(0.8), Inches(1.3), Inches(11.7), Inches(0.35))
            tf = sub_box.text_frame
            tf.word_wrap = True
            tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
            p = tf.paragraphs[0]
            p.text = subtitle
            p.font.name = "Arial"
            p.font.size = Pt(12)
            p.font.color.rgb = TEXT_MUTED

    def add_footer(slide, slide_num):
        foot_box = slide.shapes.add_textbox(Inches(0.8), Inches(7.05), Inches(11.733), Inches(0.3))
        tf = foot_box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        p.text = f"QuantLens — Options Mispricing Framework | SPIT Mumbai (Computer Engineering)"
        p.font.name = "Arial"
        p.font.size = Pt(9)
        p.font.color.rgb = TEXT_DIM

        p2 = tf.add_paragraph()
        p2.text = f"{slide_num} / 16"
        p2.alignment = PP_ALIGN.RIGHT
        p2.font.name = "Arial"
        p2.font.size = Pt(9)
        p2.font.color.rgb = TEXT_DIM

    def add_card(slide, left, top, width, height, bg_color=CARD_BG, border_color=CARD_BORDER):
        card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
        card.fill.solid()
        card.fill.fore_color.rgb = bg_color
        card.line.color.rgb = border_color
        card.line.width = Pt(1)
        return card

    # ==========================================
    # SLIDE 1: TITLE SLIDE
    # ==========================================
    s1 = prs.slides.add_slide(blank_layout)
    add_slide_background(s1)

    # Institution Logo
    if os.path.exists("blackbook/spitlogo.png"):
        s1.shapes.add_picture("blackbook/spitlogo.png", Inches(0.8), Inches(0.8), height=Inches(1.1))

    inst_box = s1.shapes.add_textbox(Inches(2.1), Inches(0.8), Inches(10.4), Inches(1.1))
    tf = inst_box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "BHARATIYA VIDYA BHAVAN'S SARDAR PATEL INSTITUTE OF TECHNOLOGY"
    p.font.name = "Arial"
    p.font.size = Pt(14)
    p.font.bold = True
    p.font.color.rgb = TEXT_MAIN

    p = tf.add_paragraph()
    p.text = "Department of Computer Engineering | Autonomous Institute Affiliated to University of Mumbai"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.color.rgb = ACCENT_CYAN

    p = tf.add_paragraph()
    p.text = "B.Tech Major Project Final Defense & Technical Evaluation | Academic Year 2025–2026"
    p.font.name = "Arial"
    p.font.size = Pt(10)
    p.font.color.rgb = TEXT_MUTED

    # Title Card
    t_card = add_card(s1, Inches(0.8), Inches(2.2), Inches(11.733), Inches(2.5))
    tf = t_card.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.4)
    tf.margin_top = Inches(0.3)

    p = tf.paragraphs[0]
    p.text = "QuantLens: A Quantitative Framework for Options Mispricing Detection"
    p.font.name = "Arial"
    p.font.size = Pt(26)
    p.font.bold = True
    p.font.color.rgb = TEXT_MAIN

    p = tf.add_paragraph()
    p.text = "Using EGARCH Volatility Forecasting, Regime-Aware VRP Inversion, and Automated Execution in the NIFTY 50 Market"
    p.font.name = "Arial"
    p.font.size = Pt(15)
    p.font.color.rgb = ACCENT_CYAN

    # Team and Guide Cards
    add_card(s1, Inches(0.8), Inches(4.9), Inches(5.7), Inches(1.8))
    tbox = s1.shapes.add_textbox(Inches(1.0), Inches(5.0), Inches(5.3), Inches(1.6))
    tf = tbox.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "PROJECT TEAM (CANDIDATES)"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    members = [
        ("Shaurya Jain", "UID: 2023300088"),
        ("Meet Mehta", "UID: 2023300140"),
        ("Heet Kothari", "UID: 2023300122")
    ]
    for name, uid in members:
        p = tf.add_paragraph()
        p.text = f"• {name}  ({uid})"
        p.font.name = "Arial"
        p.font.size = Pt(12)
        p.font.color.rgb = TEXT_MAIN

    add_card(s1, Inches(6.8), Inches(4.9), Inches(5.733), Inches(1.8))
    gbox = s1.shapes.add_textbox(Inches(7.0), Inches(5.0), Inches(5.3), Inches(1.6))
    tf = gbox.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "PROJECT MENTORSHIP & GUIDANCE"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    p = tf.add_paragraph()
    p.text = "Project Guide: Dr. Pramod Bide"
    p.font.name = "Arial"
    p.font.size = Pt(13)
    p.font.bold = True
    p.font.color.rgb = TEXT_MAIN

    p = tf.add_paragraph()
    p.text = "Associate Professor, Department of Computer Engineering"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.color.rgb = TEXT_MUTED

    p = tf.add_paragraph()
    p.text = "Head of Department: Dr. Prasenjit Bhavathankar | Principal: Dr. Bhalchandra Chaudhari"
    p.font.name = "Arial"
    p.font.size = Pt(10)
    p.font.color.rgb = TEXT_DIM

    s1.notes_slide.notes_text_frame.text = (
        "Good morning respected external examiners, Head of Department Dr. Bhavathankar, guide Dr. Pramod Bide, and faculty members.\n\n"
        "We are Shaurya Jain, Meet Mehta, and Heet Kothari. Today, we present QuantLens: an institutional-grade quantitative framework designed to detect, rank, and systematically execute options mispricing in the Indian NIFTY 50 index options market.\n\n"
        "This project bridges advanced financial econometrics with low-latency software architecture, solving the fundamental pricing paradoxes that cause over 93% of retail derivative participants to lose money."
    )

    print("Created Slide 1: Title Slide")
    prs.save("QuantLens_Major_Project_Presentation.pptx")
    return prs

create_deck()

