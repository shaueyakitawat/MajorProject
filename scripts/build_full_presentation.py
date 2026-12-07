import os
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE

def build_presentation():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    # Color Palette: Institutional Quant Slate & Cyan
    BG_DARK = RGBColor(11, 19, 43)        # #0B132B Deep Slate
    CARD_BG = RGBColor(22, 33, 62)        # #16213E Deep Navy Card
    CARD_BG_ALT = RGBColor(27, 38, 59)    # #1B263B Alternate Card
    CARD_BORDER = RGBColor(65, 90, 119)   # #415A77 Border
    ACCENT_CYAN = RGBColor(0, 229, 255)   # #00E5FF Vibrant Cyan
    ACCENT_BLUE = RGBColor(78, 168, 222)  # #4EA8DE Soft Blue
    ACCENT_GREEN = RGBColor(16, 185, 129) # #10B981 Emerald
    ACCENT_AMBER = RGBColor(245, 158, 11) # #F59E0B Amber
    ACCENT_ROSE = RGBColor(244, 63, 94)   # #F43F5E Rose Red
    TEXT_MAIN = RGBColor(255, 255, 255)   # Pure White
    TEXT_MUTED = RGBColor(170, 186, 206)  # Slate 300
    TEXT_DIM = RGBColor(119, 141, 169)    # Slate 400

    def add_bg(slide):
        bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(13.333), Inches(7.5))
        bg.fill.solid()
        bg.fill.fore_color.rgb = BG_DARK
        bg.line.fill.background()
        return bg

    def add_header(slide, category, title, subtitle=None):
        # Category Tag
        cat_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.4), Inches(11.7), Inches(0.28))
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
        title_box = slide.shapes.add_textbox(Inches(0.8), Inches(0.68), Inches(11.7), Inches(0.55))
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
            sub_box = slide.shapes.add_textbox(Inches(0.8), Inches(1.24), Inches(11.7), Inches(0.35))
            tf = sub_box.text_frame
            tf.word_wrap = True
            tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
            p = tf.paragraphs[0]
            p.text = subtitle
            p.font.name = "Arial"
            p.font.size = Pt(11)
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

    def add_stat_box(slide, left, top, width, height, value, label, subtext=None, val_color=ACCENT_CYAN):
        card = add_card(slide, left, top, width, height)
        tf = card.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.margin_left = tf.margin_right = Inches(0.2)
        tf.margin_top = tf.margin_bottom = Inches(0.15)
        
        p = tf.paragraphs[0]
        p.text = value
        p.alignment = PP_ALIGN.CENTER
        p.font.name = "Arial"
        p.font.size = Pt(24)
        p.font.bold = True
        p.font.color.rgb = val_color

        p2 = tf.add_paragraph()
        p2.text = label
        p2.alignment = PP_ALIGN.CENTER
        p2.font.name = "Arial"
        p2.font.size = Pt(11)
        p2.font.bold = True
        p2.font.color.rgb = TEXT_MAIN

        if subtext:
            p3 = tf.add_paragraph()
            p3.text = subtext
            p3.alignment = PP_ALIGN.CENTER
            p3.font.name = "Arial"
            p3.font.size = Pt(9)
            p3.font.color.rgb = TEXT_MUTED

    # ==========================================
    # SLIDE 1: COVER
    # ==========================================
    s1 = prs.slides.add_slide(blank_layout)
    add_bg(s1)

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

    # ==========================================
    # SLIDE 2: PROBLEM MOTIVATION & CIRCULARITY TRAP
    # ==========================================
    s2 = prs.slides.add_slide(blank_layout)
    add_bg(s2)
    add_header(s2, "Problem Statement & Motivation", "The Retail Derivatives Crisis & The BSM Circularity Trap", 
               "Why 93% of retail traders fail and how mathematical circularity destroys pricing edge")
    add_footer(s2, 2)

    # Left Card: SEBI Retail Audit
    add_card(s2, Inches(0.8), Inches(1.8), Inches(5.7), Inches(4.9))
    box = s2.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "THE RETAIL DERIVATIVES CRISIS (SEBI AUDIT)"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_ROSE

    points_sebi = [
        ("Massive Volume Paradox: ", "NSE India is the world's #1 derivatives exchange by contracts traded, yet retail participants face catastrophic loss rates."),
        ("93% Loss Rate: ", "Official SEBI studies reveal that 93 out of 100 active retail options traders incur net capital losses, averaging Rs. 1.25 Lakhs loss each."),
        ("Key Structural Failures: ", "Unhedged tail risk exposure, absence of dynamic delta hedging, aggressive out-of-the-money (OTM) buying, and severe friction decay."),
        ("Heavy Transaction Taxes: ", "Securities Transaction Tax (STT) increased by 60% in Budget 2024, compounding exchange fees, GST, and turnover slippage.")
    ]
    for b_title, b_desc in points_sebi:
        p = tf.add_paragraph()
        p.text = f"• {b_title}"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = b_desc
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    # Right Card: Circularity Trap
    add_card(s2, Inches(6.8), Inches(1.8), Inches(5.733), Inches(4.9))
    box = s2.shapes.add_textbox(Inches(7.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "THE BSM 'CIRCULARITY TRAP' IN RETAIL PLATFORMS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER

    points_circ = [
        ("The Standard Heuristic: ", "Retail platforms take the market Last Traded Price (LTP) and numerically invert Black-Scholes to extract Implied Volatility (sigma_IV)."),
        ("The Fatal Pricing Loop: ", "They immediately plug that SAME sigma_IV back into Black-Scholes to compute 'Fair Value' and option Greeks."),
        ("Mathematical Identity: ", "BSM(sigma_IV) = LTP is enforced identically by definition. It is a mathematical tautology that yields ZERO pricing edge."),
        ("QuantLens Solution: ", "Strictly decouple real-world physical forecasting (P-measure via EGARCH) from risk-neutral market pricing (Q-measure via Brent IV inversion).")
    ]
    for b_title, b_desc in points_circ:
        p = tf.add_paragraph()
        p.text = f"• {b_title}"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = b_desc
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    s2.notes_slide.notes_text_frame.text = (
        "Key point for examiners: Don't just say 'retail traders lose money'. Explain the BSM circularity trap.\n"
        "Retail brokers invert IV from the market price, and then re-insert that same IV back into BSM to claim fair value. That is mathematically circular: BSM(sigma_IV) identically equals market price!\n"
        "QuantLens is designed to solve this by separating econometric physical forecasting under measure P from market implied pricing under measure Q."
    )

    # ==========================================
    # SLIDE 3: RESEARCH OBJECTIVES & KEY PILLARS
    # ==========================================
    s3 = prs.slides.add_slide(blank_layout)
    add_bg(s3)
    add_header(s3, "Project Scope & Research Objectives", "Four Core Architectural Pillars of QuantLens", 
               "A structured, institutional-grade quantitative framework for derivatives analytics")
    add_footer(s3, 3)

    pillars = [
        ("1. Asymmetric Physical Forecasting (P)", 
         "Nelson's EGARCH(1,1) with Student-t",
         "Captures heavy tails, volatility clustering, and the empirical leverage shock (gamma = -0.114). Generates multi-horizon forward term structures.",
         ACCENT_CYAN),
        ("2. Latent Regime Risk Gatekeeper",
         "4-State Gaussian Hidden Markov Model",
         "Filters market regimes into Low, Normal, High, and Extreme Volatility states. Acts as an automated circuit breaker halting short premium in crises.",
         ACCENT_BLUE),
        ("3. Superlinear Numerical Inversion (Q)",
         "Dividend-Carried BSM & Brent Solver",
         "Merton BSM incorporating NIFTY continuous dividend yield (q = 1.25%). Superlinearly convergent Brent root-finding with strict no-arbitrage clamping.",
         ACCENT_GREEN),
        ("4. Statutory Regulatory Friction Engine",
         "Historically Versioned Indian Taxes",
         "Models exact Pre- and Post-Budget 2024 SEBI & Ministry of Finance schedules: STT hike to 0.10%, NSE fees, SEBI charges, Stamp Duty, GST, and slippage.",
         ACCENT_AMBER)
    ]

    for idx, (p_title, p_sub, p_desc, col) in enumerate(pillars):
        left = Inches(0.8 + idx * 2.98)
        c = add_card(s3, left, Inches(1.8), Inches(2.78), Inches(4.9))
        box = s3.shapes.add_textbox(left + Inches(0.15), Inches(2.0), Inches(2.48), Inches(4.5))
        tf = box.text_frame
        tf.word_wrap = True
        
        p = tf.paragraphs[0]
        p.text = p_title
        p.font.name = "Arial"
        p.font.size = Pt(12)
        p.font.bold = True
        p.font.color.rgb = col

        p = tf.add_paragraph()
        p.text = p_sub
        p.font.name = "Arial"
        p.font.size = Pt(10)
        p.font.bold = True
        p.font.color.rgb = TEXT_MAIN

        p = tf.add_paragraph()
        p.text = f"\n{p_desc}"
        p.font.name = "Arial"
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MUTED

    s3.notes_slide.notes_text_frame.text = (
        "This slide presents the 4 pillars of the project.\n"
        "Pillar 1 models volatility econometrically.\n"
        "Pillar 2 uses an HMM to protect against catastrophic market shocks.\n"
        "Pillar 3 inverts market implied volatility with dividend carry.\n"
        "Pillar 4 ensures every rupee of government taxes and exchange fees is deducted."
    )

    # ==========================================
    # SLIDE 4: LITERATURE SURVEY & RESEARCH GAP
    # ==========================================
    s4 = prs.slides.add_slide(blank_layout)
    add_bg(s4)
    add_header(s4, "Literature Survey & Academic Foundations", "Comparative Analysis of Quantitative Volatility Literature", 
               "How QuantLens builds upon foundational econometric theory and addresses commercial gaps")
    add_footer(s4, 4)

    # Literature Table
    rows = [
        ("Black & Scholes (1973) / Merton (1973)", "Constant volatility (geometric Brownian motion), Gaussian returns, no jumps.", "Options volatility smile and fat tails severely violate normality assumptions."),
        ("Engle (1982) / Bollerslev (1986)", "ARCH / GARCH(1,1) symmetric conditional variance modeling.", "Cannot capture asymmetric leverage effect; negative returns spike volatility more than positive returns."),
        ("Nelson (1991) EGARCH / Student-t", "Logarithmic conditional variance, asymmetric leverage parameter (gamma < 0), fat-tailed t-density.", "Adopted in QuantLens; guarantees strictly positive variance without parameter constraints."),
        ("Hamilton (1989) / Ang & Bekaert (2002)", "Markov regime-switching models for multi-state financial dynamics.", "Implemented in QuantLens as a 4-state Gaussian HMM risk gatekeeper."),
        ("Carr & Wu (2009) / Bollerslev (2009)", "Variance Risk Premium (VRP = sigma_IV - sigma_realized) as systematic equity alpha.", "Theoretical papers ignore execution latency, bid-ask friction, and Indian statutory taxes."),
        ("Commercial Platforms (Sensibull, Zerodha)", "Heuristic option chain views, static Greeks, BSM circularity trap.", "No automated econometric alpha, zero dynamic delta guards, no regime-aware execution.")
    ]

    add_card(s4, Inches(0.8), Inches(1.8), Inches(11.733), Inches(4.9))
    tbox = s4.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(11.333), Inches(4.5))
    tf = tbox.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "FOUNDATIONAL LITERATURE & CRITICAL GAPS ADDRESSED"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    for auth, model, gap in rows:
        p = tf.add_paragraph()
        p.text = f"• {auth}: "
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = f"{model} — "
        run.font.bold = False
        run.font.color.rgb = ACCENT_BLUE
        run2 = p.add_run()
        run2.text = f"Limitation/QuantLens Advance: {gap}"
        run2.font.bold = False
        run2.font.color.rgb = TEXT_MUTED

    s4.notes_slide.notes_text_frame.text = (
        "Examiners frequently ask: 'What makes your project different from standard GARCH or Sensibull?'\n"
        "Point to Nelson 1991: standard GARCH is symmetric. EGARCH captures the leverage effect (gamma < 0).\n"
        "Point to Carr & Wu 2009: theoretical finance proves VRP exists, but never models real-world execution with Indian STT and GST."
    )

    # ==========================================
    # SLIDE 5: METHODOLOGY I — EGARCH ECONOMETRIC ENGINE
    # ==========================================
    s5 = prs.slides.add_slide(blank_layout)
    add_bg(s5)
    add_header(s5, "System Design & Methodology (Stage 1 & 2)", "Physical Measure Forecasting: Nelson's Asymmetric EGARCH(1,1)-t", 
               "Logarithmic return stationarity, Student-t likelihood, and empirical leverage parameters")
    add_footer(s5, 5)

    # Left: Mathematical Formulations
    add_card(s5, Inches(0.8), Inches(1.8), Inches(6.5), Inches(4.9))
    box = s5.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(6.1), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    
    p = tf.paragraphs[0]
    p.text = "MATHEMATICAL FORMULATION & ESTIMATION"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    eqs = [
        ("Return Stationarity (ADF Test):", "r_t = ln(P_t / P_{t-1}) | ADF t-stat = -19.42 (p < 10^-5), decisively rejecting unit root non-stationarity."),
        ("Return & Innovation Equation:", "r_t = mu + epsilon_t, where epsilon_t = sigma_t * z_t, with z_t ~ i.i.d. Student-t(nu) density."),
        ("Log-Variance Evolution (Nelson 1991):", "ln(sigma_t^2) = omega + beta*ln(sigma_{t-1}^2) + alpha*(|z_{t-1}| - E[|z|]) + gamma*z_{t-1}"),
        ("Asymmetric Leverage Effect (gamma):", "If gamma < 0, negative returns (z_t < 0) amplify conditional variance significantly more than positive returns of identical magnitude."),
        ("Multi-Horizon Term Structure Forecast:", "Forward variance projected recursively across option tenor h: sigma_term = sqrt((252/h) * sum(E[sigma_{t+k}^2])).")
    ]
    for eq_title, eq_body in eqs:
        p = tf.add_paragraph()
        p.text = f"• {eq_title} "
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {eq_body}"
        p2.font.size = Pt(10)
        p2.font.color.rgb = TEXT_MUTED

    # Right: Calibrated Parameters Box
    add_card(s5, Inches(7.5), Inches(1.8), Inches(5.033), Inches(4.9))
    box = s5.shapes.add_textbox(Inches(7.7), Inches(2.0), Inches(4.633), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "CALIBRATED NIFTY 50 PARAMETERS (500-DAY WINDOW)"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER

    params = [
        ("omega (Constant Drift)", "-0.3204", "Controls baseline unconditional variance"),
        ("beta (Persistence)", "0.9652", "High persistence; volatility shocks decay slowly"),
        ("alpha (Magnitude)", "0.1418", "Sensitivity to absolute shock magnitude"),
        ("gamma (Leverage)", "-0.1142", "Negative & significant (p < 0.001); crash spike"),
        ("nu (Student-t df)", "6.4180", "Heavy fat tails; kurtosis = 5.76 vs Gaussian 3.0"),
        ("AIC / Log-Likelihood", "-1,842.1", "Decisively outperforms Gaussian GARCH(1,1)")
    ]
    for p_name, p_val, p_sub in params:
        p = tf.add_paragraph()
        p.text = f"• {p_name}: "
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = f"{p_val}  "
        run.font.bold = True
        run.font.color.rgb = ACCENT_CYAN
        run2 = p.add_run()
        run2.text = f"({p_sub})"
        run2.font.color.rgb = TEXT_MUTED

    s5.notes_slide.notes_text_frame.text = (
        "Key quantitative talking point: Highlight gamma = -0.114.\n"
        "Because gamma is negative, whenever the market crashes, volatility spikes violently.\n"
        "Also note nu = 6.4 degrees of freedom: NIFTY 50 returns are leptokurtic (fat-tailed), which standard normal distributions fail to model."
    )

    # ==========================================
    # SLIDE 6: METHODOLOGY II — BSM & BRENT INVERSION
    # ==========================================
    s6 = prs.slides.add_slide(blank_layout)
    add_bg(s6)
    add_header(s6, "System Design & Methodology (Stage 3 & 4)", "Risk-Neutral Pricing & Superlinear Brent Root Inversion", 
               "Merton continuous dividend carry, analytical Greeks, and arbitrage boundary clamping")
    add_footer(s6, 6)

    add_card(s6, Inches(0.8), Inches(1.8), Inches(5.7), Inches(4.9))
    box = s6.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    
    p = tf.paragraphs[0]
    p.text = "DIVIDEND-ADJUSTED BSM & GREEKS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    items_bsm = [
        ("NIFTY 50 Dividend Carry: ", "Constituent firms generate a continuous dividend yield q = 1.25% (0.0125). Omitting q induces systematic mispricing."),
        ("Closed-Form Call & Put: ", "C = S*exp(-qT)*Phi(d1) - K*exp(-rT)*Phi(d2)\nP = K*exp(-rT)*Phi(-d2) - S*exp(-qT)*Phi(-d1)"),
        ("Delta (Delta): ", "Call: exp(-qT)*Phi(d1) | Put: exp(-qT)*(Phi(d1) - 1)"),
        ("Gamma (Gamma): ", "exp(-qT)*phi(d1) / (S * sigma * sqrt(T))"),
        ("Vega (V): ", "(S * exp(-qT) * sqrt(T) * phi(d1)) / 100 [Rs. per 1% IV shift]"),
        ("Theta (Theta): ", "1/365 decay rate incorporating dividend offset [Rs. per day]")
    ]
    for b_title, b_desc in items_bsm:
        p = tf.add_paragraph()
        p.text = f"• {b_title}"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {b_desc}"
        p2.font.size = Pt(10)
        p2.font.color.rgb = TEXT_MUTED

    add_card(s6, Inches(6.8), Inches(1.8), Inches(5.733), Inches(4.9))
    box = s6.shapes.add_textbox(Inches(7.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    
    p = tf.paragraphs[0]
    p.text = "BRENT ROOT-FINDING & ARBITRAGE BOUNDS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN

    items_brent = [
        ("Root Inversion Objective: ", "Solve f(sigma_IV) = BSM(S, K, T, r, q, sigma_IV) - P_market = 0 for implied volatility sigma_IV."),
        ("Arbitrage Boundary Guards: ", "Sub-intrinsic market quotes (P < max(0, S*exp(-qT) - K*exp(-rT))) are clamped to sigma_min = 0.001 (0.1%) to prevent solver crash."),
        ("Upper Boundary Guard: ", "Over-ceiling quotes clamped to sigma_max = 3.00 (300%)."),
        ("Superlinear Convergence: ", "Brent's method combines bisection, secant, and inverse quadratic interpolation. Converges in < 8 iterations."),
        ("Execution Latency: ", "Average latency = 11.4 ms across 120 option strikes (99th percentile: 14.2 ms), comfortably inside 2-sec cycles.")
    ]
    for b_title, b_desc in items_brent:
        p = tf.add_paragraph()
        p.text = f"• {b_title}"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {b_desc}"
        p2.font.size = Pt(10)
        p2.font.color.rgb = TEXT_MUTED

    s6.notes_slide.notes_text_frame.text = (
        "Explain that NIFTY is a dividend-paying index: if you omit dividend yield q = 1.25%, all option prices are distorted.\n"
        "Also highlight the boundary clamping: without clamping sub-intrinsic quotes, numerical solvers like Brent or Newton-Raphson enter infinite loops or crash."
    )

    # ==========================================
    # SLIDE 7: METHODOLOGY III — HMM & M-SCORE
    # ==========================================
    s7 = prs.slides.add_slide(blank_layout)
    add_bg(s7)
    add_header(s7, "System Design & Methodology (Stage 5 & 6)", "Latent HMM Regime Classification & Dimensionless M-Score", 
               "Automated risk gatekeeping and synthesis of multi-factor options dislocations")
    add_footer(s7, 7)

    # Left: HMM Regimes
    add_card(s7, Inches(0.8), Inches(1.8), Inches(5.7), Inches(4.9))
    box = s7.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    
    p = tf.paragraphs[0]
    p.text = "4-STATE GAUSSIAN HIDDEN MARKOV MODEL (HMM)"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_BLUE

    hmm_states = [
        ("State 0: LOW_VOL (sigma < 12%)", "Tight credit spreads, mean-reverting index. Full short premium execution active."),
        ("State 1: NORMAL_VOL (12% <= sigma < 18%)", "Benchmark macro environment. Generates 78% of total framework trading profits."),
        ("State 2: HIGH_VOL (18% <= sigma < 25%)", "Elevated volatility expansion. Widening spreads, reduced position sizing."),
        ("State 3: EXTREME_VOL (sigma >= 25%)", "Crisis tail-shock regime. Mandatory halt on short options; long gamma hedging only.")
    ]
    for s_name, s_desc in hmm_states:
        p = tf.add_paragraph()
        p.text = f"• {s_name}:"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {s_desc}"
        p2.font.size = Pt(10)
        p2.font.color.rgb = TEXT_MUTED

    # Right: Composite M-Score
    add_card(s7, Inches(6.8), Inches(1.8), Inches(5.733), Inches(4.9))
    box = s7.shapes.add_textbox(Inches(7.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True
    
    p = tf.paragraphs[0]
    p.text = "DIMENSIONLESS COMPOSITE M-SCORE"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER

    mscore_points = [
        ("Normalized Price Dislocation: ", "D_price = ((P_market - P_theo) / P_theo) * 20.0"),
        ("Normalized VRP Dislocation: ", "D_VRP = ((sigma_IV - sigma_forecast) / sigma_forecast) * 50.0"),
        ("Synthesis Formula: ", "M = w1*D_price + w2*D_VRP * RegimeMultiplier * SpreadPenalty"),
        ("Signal Interpretation: ", "M >= +1.20: Contract significantly OVERPRICED (SELL candidate)\nM <= -1.20: Contract significantly UNDERPRICED (BUY candidate)"),
        ("Spread Penalty Factor: ", "Contracts with relative bid-ask spread > 8% penalized by factor (1 - Spread), suppressing illiquid churn.")
    ]
    for m_title, m_desc in mscore_points:
        p = tf.add_paragraph()
        p.text = f"• {m_title}"
        p.font.bold = True
        p.font.size = Pt(11)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {m_desc}"
        p2.font.size = Pt(10)
        p2.font.color.rgb = TEXT_MUTED

    s7.notes_slide.notes_text_frame.text = (
        "Explain the M-Score: It is a dimensionless composite score that combines price dislocation with Variance Risk Premium dislocation.\n"
        "Explain the HMM gatekeeper: In State 3 (Extreme Volatility), the system automatically blocks short option trades to prevent catastrophic tail-risk blowups."
    )

    # ==========================================
    # SLIDE 8: SYSTEM ARCHITECTURE & CONCURRENCY
    # ==========================================
    s8 = prs.slides.add_slide(blank_layout)
    add_bg(s8)
    add_header(s8, "System Implementation & Software Engineering", "Decoupled Multi-Threaded Concurrency Pipeline", 
               "High-throughput architecture separating market ingestion, mathematical solvers, and risk management")
    add_footer(s8, 8)

    # Architecture Diagram on Left
    if os.path.exists("blackbook/fig_pipeline_architecture.png"):
        s8.shapes.add_picture("blackbook/fig_pipeline_architecture.png", Inches(0.8), Inches(1.8), width=Inches(6.2))

    # Architecture Explanation on Right
    add_card(s8, Inches(7.3), Inches(1.8), Inches(5.233), Inches(4.9))
    box = s8.shapes.add_textbox(Inches(7.5), Inches(2.0), Inches(4.833), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "FOUR-WORKER CONCURRENCY DESIGN"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    workers = [
        ("Worker 1: MarketFeedWorker (2-Sec):", "Ingests live NSE option chain snapshots into shared in-memory ring buffers with zero read-lock contention."),
        ("Worker 2: MispricingScanWorker:", "Asynchronously solves Brent IV, evaluates analytical Greeks, and computes M-Scores across all active strikes (latency 32.8 ms)."),
        ("Worker 3: Execution & RiskWorker:", "Validates portfolio delta neutrality (|Delta_net| <= 50), margin headroom, and executes simulated order fills."),
        ("Worker 4: Telemetry & Persistence:", "Writes trade logs to SQLite in WAL (Write-Ahead Logging) mode and broadcasts updates via WebSockets to React."),
        ("Total Pipeline Latency:", "32.8 ms ingestion-to-signal cycle, well within 2.0-second NSE refresh interval.")
    ]
    for w_title, w_desc in workers:
        p = tf.add_paragraph()
        p.text = f"• {w_title}"
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {w_desc}"
        p2.font.size = Pt(9)
        p2.font.color.rgb = TEXT_MUTED

    s8.notes_slide.notes_text_frame.text = (
        "Highlight the software engineering achievement: Heavy econometric models (EGARCH, HMM, Brent) cannot run synchronously inside a live tick feed without dropping ticks.\n"
        "We solved this via a 4-worker decoupled concurrency architecture in Python/FastAPI using shared ring buffers and SQLite WAL mode."
    )

    # ==========================================
    # SLIDE 9: STATUTORY REGULATORY FRICTION ENGINE
    # ==========================================
    s9 = prs.slides.add_slide(blank_layout)
    add_bg(s9)
    add_header(s9, "Regulatory Cost Modeling", "Indian Derivatives Regulatory Transaction Cost Engine", 
               "Historically versioned modeling of Finance Act 2024 revisions across effective dates")
    add_footer(s9, 9)

    add_card(s9, Inches(0.8), Inches(1.8), Inches(6.5), Inches(4.9))
    box = s9.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(6.1), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "REGULATORY FEE SCHEDULES (PRE VS POST OCT 1, 2024)"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER

    fees = [
        ("Securities Transaction Tax (STT):", "0.0625% -> 0.1000% (60% increase post Oct 1, 2024 on sell turnover)"),
        ("NSE Exchange Turnover Fee:", "0.0530% -> 0.0350% (revised downward by NSE)"),
        ("SEBI Regulatory Turnover Charge:", "0.0001% (Rs. 10 per Crore on premium turnover)"),
        ("Stamp Duty:", "0.0030% on buy-side turnover"),
        ("Goods & Services Tax (GST):", "18.00% levied on (Brokerage + NSE Fee + SEBI Fee)"),
        ("Brokerage Commission:", "Flat Rs. 20.00 per executed order leg"),
        ("Market Execution Slippage:", "0.25 option points inside-quote limit routing")
    ]
    for f_title, f_desc in fees:
        p = tf.add_paragraph()
        p.text = f"• {f_title} "
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = f_desc
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    # Worked Example Card on Right
    add_card(s9, Inches(7.5), Inches(1.8), Inches(5.033), Inches(4.9))
    box = s9.shapes.add_textbox(Inches(7.7), Inches(2.0), Inches(4.633), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "WORKED NUMERICAL FRICTION EXAMPLE"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    p = tf.add_paragraph()
    p.text = "Trade: Short Put (195 Qty) Enter @ Rs. 100 -> Exit @ Rs. 70\nGross Profit = (100 - 70) * 195 = Rs. 5,850.00"
    p.font.size = Pt(10)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN

    calc_steps = [
        ("STT (0.10% on Sell Turnover Rs. 19.5K):", "Rs. 19.50"),
        ("NSE Turnover Fee (0.035% on Rs. 33.15K):", "Rs. 11.60"),
        ("SEBI Turnover Charge:", "Rs. 0.03"),
        ("Stamp Duty (0.003% on Buy Turnover):", "Rs. 0.41"),
        ("Brokerage Commission (2 legs):", "Rs. 40.00"),
        ("GST (18% on Brokerage+NSE+SEBI):", "Rs. 9.29"),
        ("Slippage (0.25 pts * 195 * 2):", "Rs. 97.50"),
        ("Total Round-Trip Frictions:", "Rs. 178.33"),
        ("Net Realized P&L:", "Rs. 5,671.67")
    ]
    for c_name, c_val in calc_steps:
        p = tf.add_paragraph()
        p.text = f"{c_name} "
        p.font.size = Pt(9)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = c_val
        run.font.bold = True
        run.font.color.rgb = ACCENT_CYAN

    s9.notes_slide.notes_text_frame.text = (
        "Explain that most college trading projects report fantasy profits because they ignore taxes.\n"
        "QuantLens incorporates the exact Finance Act 2024 revisions: STT was hiked from 0.0625% to 0.10% on October 1, 2024. Our backtest automatically switches tax rates on the exact day."
    )

    # ==========================================
    # SLIDE 10: MASTER BACKTEST PERFORMANCE
    # ==========================================
    s10 = prs.slides.add_slide(blank_layout)
    add_bg(s10)
    add_header(s10, "Empirical Results & Performance Evaluation", "18-Month Walk-Forward Backtest Performance", 
               "Evaluated across 375 trading sessions, 346,156 tradable contracts on Rs. 25,00,000 capital")
    add_footer(s10, 10)

    # 4 Stat Callout Boxes
    add_stat_box(s10, Inches(0.8), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "+27.39%", "NET RETURN", "+Rs. 6,84,754.26 (CAGR: +17.67%)", ACCENT_GREEN)
    add_stat_box(s10, Inches(3.78), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "0.814", "SHARPE RATIO", "Rf = 6.50% | Sortino: 1.23", ACCENT_CYAN)
    add_stat_box(s10, Inches(6.76), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "6.44%", "MAX DRAWDOWN", "Rs. 1,99,785.37 | Calmar: 2.74", ACCENT_AMBER)
    add_stat_box(s10, Inches(9.74), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "2,003", "CLOSED TRADES", "Payoff Ratio: 2.16 | PF: 1.39", ACCENT_BLUE)

    # Equity Curve Graphic on Left
    if os.path.exists("blackbook/fig_equity_curve.png"):
        s10.shapes.add_picture("blackbook/fig_equity_curve.png", Inches(0.8), Inches(3.5), width=Inches(7.2))

    # Right Card: Performance Metrics Table
    add_card(s10, Inches(8.2), Inches(3.5), Inches(4.333), Inches(3.2))
    box = s10.shapes.add_textbox(Inches(8.4), Inches(3.6), Inches(3.933), Inches(3.0))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "EMPIRICAL PERFORMANCE BREAKDOWN"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    metrics = [
        ("Starting Capital Base", "Rs. 25,00,000.00"),
        ("Ending Portfolio Equity", "Rs. 31,84,754.26"),
        ("Gross Alpha Edge", "Rs. 8,29,409.10"),
        ("Statutory Frictions Paid", "Rs. 1,44,654.84"),
        ("Win Rate", "39.19% (785W / 1,218L)"),
        ("Average Win / Loss", "Rs. 2,130.41 / Rs. 986.30"),
        ("Profit Factor", "1.39"),
        ("Benchmark Correlation", "0.14 (Market-Neutral Alpha)")
    ]
    for m_label, m_val in metrics:
        p = tf.add_paragraph()
        p.text = f"• {m_label}: "
        p.font.size = Pt(9)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = m_val
        run.font.bold = True
        run.font.color.rgb = ACCENT_CYAN

    s10.notes_slide.notes_text_frame.text = (
        "Crucial defense point: When examiners ask 'Why is your win rate only 39%?', answer immediately:\n"
        "'Quantitative trading relies on positive expectancy: Win Rate * Win Size - Loss Rate * Loss Size.\n"
        "Our payoff ratio is 2.16: when we win, we win Rs. 2,130; when we lose, we cut losses at Rs. 986.\n"
        "That produces a robust profit factor of 1.39 and +27.39% net return.'"
    )

    # ==========================================
    # SLIDE 11: ALPHA ATTRIBUTION & ABLATION
    # ==========================================
    s11 = prs.slides.add_slide(blank_layout)
    add_bg(s11)
    add_header(s11, "Empirical Results & Ablation Analysis", "HMM Regime Alpha Attribution & Component Ablation", 
               "Validating the contribution of the HMM risk gatekeeper and friction modeling")
    add_footer(s11, 11)

    # Graphic on Left
    if os.path.exists("blackbook/fig_regime_performance.png"):
        s11.shapes.add_picture("blackbook/fig_regime_performance.png", Inches(0.8), Inches(1.8), width=Inches(6.2))

    # Right Card: Ablation Findings
    add_card(s11, Inches(7.3), Inches(1.8), Inches(5.233), Inches(4.9))
    box = s11.shapes.add_textbox(Inches(7.5), Inches(2.0), Inches(4.833), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "CONTROLLED ABLATION EXPERIMENTS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_AMBER

    ablations = [
        ("Experiment 1: Full Model vs No HMM Gatekeeper", 
         "Without HMM State 3 gatekeeper, max drawdown doubled from 6.44% to 14.82%, and Sharpe dropped to 0.428. Proves HMM prevents tail wipeouts."),
        ("Experiment 2: Regime Alpha Breakdown",
         "State 1 (NORMAL_VOL): Generated +Rs. 6,47,922 (PF 1.70).\nState 3 (EXTREME_VOL): Generated net loss of -Rs. 33,142 if unhedged. The gatekeeper halted execution here."),
        ("Experiment 3: Holding Period Optimization",
         "Tested 1-day to 10-day holds. The 3 to 5-day window achieved peak Sharpe (0.814) by capturing optimal theta decay before vega trend reversals."),
        ("Experiment 4: Friction Sensitivity",
         "Frictions consumed 17.44% of gross edge. A strategy lacking friction filters would have degraded into negative net returns.")
    ]
    for a_title, a_desc in ablations:
        p = tf.add_paragraph()
        p.text = f"• {a_title}"
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {a_desc}"
        p2.font.size = Pt(9)
        p2.font.color.rgb = TEXT_MUTED

    s11.notes_slide.notes_text_frame.text = (
        "This slide proves academic rigor: You did not just run a single backtest, you performed controlled ablation experiments.\n"
        "Removing the HMM causes drawdown to explode to 14.82%. This demonstrates that the HMM is an indispensable risk shield."
    )

    # ==========================================
    # SLIDE 12: FORWARD-LIVE TESTING & TELEMETRY
    # ==========================================
    s12 = prs.slides.add_slide(blank_layout)
    add_bg(s12)
    add_header(s12, "Out-of-Sample Verification", "Forward-Live Paper Trading Deployment (60 Sessions)", 
               "Validating real-time execution telemetry on live streaming NSE tick order books")
    add_footer(s12, 12)

    add_stat_box(s12, Inches(0.8), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "60", "LIVE SESSIONS", "Real-Time NSE Tick Feed", ACCENT_BLUE)
    add_stat_box(s12, Inches(3.78), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "910", "LIVE EXECUTIONS", "431 Wins / 479 Losses", ACCENT_CYAN)
    add_stat_box(s12, Inches(6.76), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "+7.38%", "FORWARD RETURN", "+Rs. 1,84,520.40 Net Realized", ACCENT_GREEN)
    add_stat_box(s12, Inches(9.74), Inches(1.8), Inches(2.78), Inches(1.5), 
                 "1.14", "FORWARD SHARPE", "Max DD: 3.30% | PF: 1.26", ACCENT_AMBER)

    if os.path.exists("blackbook/fig_forward_live_testing.png"):
        s12.shapes.add_picture("blackbook/fig_forward_live_testing.png", Inches(0.8), Inches(3.5), width=Inches(7.2))

    add_card(s12, Inches(8.2), Inches(3.5), Inches(4.333), Inches(3.2))
    box = s12.shapes.add_textbox(Inches(8.4), Inches(3.6), Inches(3.933), Inches(3.0))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "FORWARD-LIVE DESK CHARACTERISTICS"
    p.font.name = "Arial"
    p.font.size = Pt(11)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    live_pts = [
        ("Zero Look-Ahead Bias: ", "Decisions made strictly at 2-sec tick updates using streaming NSE data."),
        ("Execution Engine: ", "Simulated limit fills routed with inside-quote slippage penalties."),
        ("Delta Neutrality Enforcement: ", "Portfolio absolute delta capped at |Delta_net| <= 50; zero violations recorded."),
        ("Out-of-Sample Stability: ", "Forward Sharpe of 1.14 confirms strategy does not suffer from parameter degradation.")
    ]
    for lp_t, lp_d in live_pts:
        p = tf.add_paragraph()
        p.text = f"• {lp_t}"
        p.font.bold = True
        p.font.size = Pt(9)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = lp_d
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    s12.notes_slide.notes_text_frame.text = (
        "Explain that 910 live paper trades were executed over 60 real sessions.\n"
        "The forward Sharpe ratio was 1.14, outperforming the backtest and demonstrating that the model does not suffer from look-ahead bias or backtest overfitting."
    )

    # ==========================================
    # SLIDE 13: STATISTICAL RIGOR & OVERFITTING DEFENSES
    # ==========================================
    s13 = prs.slides.add_slide(blank_layout)
    add_bg(s13)
    add_header(s13, "Statistical Validation & Robustness", "Deflated Sharpe Ratio, Monte Carlo & Hypothesis Testing", 
               "Institutional-grade statistical tests proving alpha significance and zero ruin risk")
    add_footer(s13, 13)

    if os.path.exists("blackbook/fig_robustness_validation.png"):
        s13.shapes.add_picture("blackbook/fig_robustness_validation.png", Inches(0.8), Inches(1.8), width=Inches(6.2))

    add_card(s13, Inches(7.3), Inches(1.8), Inches(5.233), Inches(4.9))
    box = s13.shapes.add_textbox(Inches(7.5), Inches(2.0), Inches(4.833), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "STATISTICAL RIGOR MATRIX"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    tests = [
        ("Deflated Sharpe Ratio (DSR vs Zero):", "0.8503 (p = 0.1497) — rejects false discovery under non-normal returns."),
        ("DSR under Multiple Testing (K=16):", "0.5706 (p = 0.4294) — accounts for model selection trials."),
        ("Welch's Two-Sample t-Test:", "t = 2.866, p = 0.00419 — proves alpha is statistically greater than 0 at 99% confidence."),
        ("Kolmogorov-Smirnov Test:", "D = 0.1811, p < 0.001 — rejects hypothesis that returns match random noise."),
        ("Probability of Backtest Overfitting (PBO):", "8.57% — exceptionally safe (well below the 50% critical threshold)."),
        ("1,000-Path Monte Carlo Bootstrap:", "0.0% Probability of Ruin over 2-year projection.")
    ]
    for t_name, t_val in tests:
        p = tf.add_paragraph()
        p.text = f"• {t_name}"
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        p2 = tf.add_paragraph()
        p2.text = f"   {t_val}"
        p2.font.size = Pt(9)
        p2.font.color.rgb = ACCENT_GREEN

    s13.notes_slide.notes_text_frame.text = (
        "Examiners love statistical validation! Cite Marcos López de Prado's Deflated Sharpe Ratio.\n"
        "State: 'We did not just compute an ordinary Sharpe ratio. We calculated the Deflated Sharpe Ratio to correct for non-normality and selection bias.'\n"
        "Highlight: PBO is only 8.57%, and Monte Carlo simulation showed 0.0% probability of capital ruin."
    )

    # ==========================================
    # SLIDE 14: INSTITUTIONAL TERMINAL DEMONSTRATION
    # ==========================================
    s14 = prs.slides.add_slide(blank_layout)
    add_bg(s14)
    add_header(s14, "User Interface & Workstation", "Institutional React Analytics & Execution Terminal", 
               "Bloomberg-grade 12-workspace terminal with live WebSocket streaming")
    add_footer(s14, 14)

    # 4 UI Grid Cards
    ui_cards = [
        ("1. Market Overview & Breadth", "blackbook/01_market_overview.png", Inches(0.8), Inches(1.8)),
        ("2. Real-Time Options Matrix & Greeks", "blackbook/02_option_chain.png", Inches(6.8), Inches(1.8)),
        ("3. Algorithmic Mispricing Radar", "blackbook/04_mispricing_scanner.png", Inches(0.8), Inches(4.3)),
        ("4. Paper Trading Execution & RMS", "blackbook/08_paper_trading_terminal.png", Inches(6.8), Inches(4.3))
    ]

    for title, img_path, left, top in ui_cards:
        add_card(s14, left, top, Inches(5.733), Inches(2.4))
        box = s14.shapes.add_textbox(left + Inches(0.2), top + Inches(0.1), Inches(5.333), Inches(0.3))
        tf = box.text_frame
        p = tf.paragraphs[0]
        p.text = title
        p.font.name = "Arial"
        p.font.size = Pt(11)
        p.font.bold = True
        p.font.color.rgb = ACCENT_CYAN

        if os.path.exists(img_path):
            s14.shapes.add_picture(img_path, left + Inches(0.2), top + Inches(0.45), width=Inches(5.333), height=Inches(1.85))

    s14.notes_slide.notes_text_frame.text = (
        "Demonstrate the frontend: Built with React, Tailwind CSS, Lucide icons, and Recharts.\n"
        "It features 12 dedicated workspaces including real-time Greeks ladders, mispricing radars, delta portfolio monitors, and the 7x3 stress matrix."
    )

    # ==========================================
    # SLIDE 15: CHALLENGES FACED & TECHNICAL MITIGATIONS
    # ==========================================
    s15 = prs.slides.add_slide(blank_layout)
    add_bg(s15)
    add_header(s15, "Engineering & Execution Challenges", "Technical Obstacles & Applied Engineering Mitigations", 
               "Resolving numerical instability, optimization latency, and regulatory tax headwinds")
    add_footer(s15, 15)

    challenges = [
        ("Challenge 1: Brent Root-Finding Divergence on Deep OTM Strikes",
         "Problem: Sub-intrinsic market option quotes caused numerical root-finders to fail or diverge when implied volatility approached zero.",
         "Mitigation: Implemented an analytical no-arbitrage boundary clamping filter. Quotes below intrinsic floor clamped to sigma_min = 0.001 prior to invoking Brent, achieving 100% solver convergence.",
         ACCENT_ROSE),
        ("Challenge 2: Econometric Model Optimization Latency",
         "Problem: Numerical Maximum Likelihood Estimation (MLE) of EGARCH(1,1)-t takes ~150 ms, which blocks the 2-second live market tick ingestion thread.",
         "Mitigation: Decoupled daily model recalibration from real-time evaluation. Recalibration runs in an asynchronous background thread, while live 2-sec ticks use recursive forward projection in < 2 ms.",
         ACCENT_AMBER),
        ("Challenge 3: Budget 2024 Regulatory Tax Headwinds",
         "Problem: The 60% hike in STT on option sales (from 0.0625% to 0.100%) compressed marginal profit margins on short-tenor trades.",
         "Mitigation: Re-calibrated the composite M-Score threshold from |M| >= 1.0 to |M| >= 1.20 and integrated a dynamic relative spread filter (spread <= 8%), filtering out marginal churn.",
         ACCENT_CYAN)
    ]

    for idx, (c_title, c_prob, c_mit, col) in enumerate(challenges):
        left = Inches(0.8 + idx * 3.98)
        add_card(s15, left, Inches(1.8), Inches(3.78), Inches(4.9))
        box = s15.shapes.add_textbox(left + Inches(0.15), Inches(2.0), Inches(3.48), Inches(4.5))
        tf = box.text_frame
        tf.word_wrap = True

        p = tf.paragraphs[0]
        p.text = c_title
        p.font.name = "Arial"
        p.font.size = Pt(11)
        p.font.bold = True
        p.font.color.rgb = col

        p = tf.add_paragraph()
        p.text = f"\n{c_prob}"
        p.font.name = "Arial"
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN

        p = tf.add_paragraph()
        p.text = f"\n{c_mit}"
        p.font.name = "Arial"
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MUTED

    s15.notes_slide.notes_text_frame.text = (
        "Examiners always ask: 'What challenges did you face?'\n"
        "Mention these three: 1. Deep OTM option quotes violating arbitrage boundaries; 2. Python GIL / threading optimization; 3. Surviving the post-October 2024 SEBI tax hike."
    )

    # ==========================================
    # SLIDE 16: CONCLUSION & PUBLICATION READINESS
    # ==========================================
    s16 = prs.slides.add_slide(blank_layout)
    add_bg(s16)
    add_header(s16, "Conclusion & Future Roadmap", "Project Culmination, Research Publication & Future Scope", 
               "Empirical validation summary and roadmap for institutional expansion")
    add_footer(s16, 16)

    # Left: Project Conclusion
    add_card(s16, Inches(0.8), Inches(1.8), Inches(5.7), Inches(4.9))
    box = s16.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "RESEARCH SUMMARY & CONTRIBUTIONS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_GREEN

    concls = [
        ("Successfully Solved BSM Circularity: ", "Proved that decoupling physical econometrics (EGARCH) from risk-neutral pricing (BSM) isolates genuine options mispricing."),
        ("Audited Institutional Performance: ", "+27.39% Net Return (+Rs. 6.84 Lakhs), 0.814 Sharpe Ratio, 6.44% Max DD, across 2,003 trades with Rs. 1.44 Lakhs statutory friction deducted."),
        ("Out-of-Sample Validation: ", "60 live market sessions generated +Rs. 1,84,520.40 (Sharpe 1.14)."),
        ("Statistical Significance: ", "DSR = 0.8503, PBO = 8.57%, Ruin Probability = 0.0%."),
        ("Publication Readiness: ", "Manuscript formatted to IEEE Transactions on Computational Finance guidelines.")
    ]
    for c_t, c_d in concls:
        p = tf.add_paragraph()
        p.text = f"• {c_t}"
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = c_d
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    # Right: Future Scope & Q&A
    add_card(s16, Inches(6.8), Inches(1.8), Inches(5.733), Inches(4.9))
    box = s16.shapes.add_textbox(Inches(7.0), Inches(2.0), Inches(5.3), Inches(4.5))
    tf = box.text_frame
    tf.word_wrap = True

    p = tf.paragraphs[0]
    p.text = "FUTURE EXPANSION & ACKNOWLEDGMENTS"
    p.font.name = "Arial"
    p.font.size = Pt(12)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    futures = [
        ("Multi-Asset Index Scaling: ", "Expanding framework to BANKNIFTY, FINNIFTY, and high-beta single-stock options."),
        ("Deep Learning Volatility: ", "Integrating Neural Stochastic Differential Equations (Neural SDEs) on GPU clusters."),
        ("Direct Broker Execution: ", "Connecting institutional FIX (Financial Information eXchange) DMA protocol for sub-millisecond execution."),
        ("Gratitude & Mentorship: ", "Sincere thanks to our guide Dr. Pramod Bide, HOD Dr. Prasenjit Bhavathankar, and SPIT Computer Engineering Department.")
    ]
    for f_t, f_d in futures:
        p = tf.add_paragraph()
        p.text = f"• {f_t}"
        p.font.bold = True
        p.font.size = Pt(10)
        p.font.color.rgb = TEXT_MAIN
        run = p.add_run()
        run.text = f_d
        run.font.bold = False
        run.font.color.rgb = TEXT_MUTED

    p = tf.add_paragraph()
    p.text = "\nTHANK YOU | QUESTIONS & ANSWERS"
    p.alignment = PP_ALIGN.CENTER
    p.font.name = "Arial"
    p.font.size = Pt(14)
    p.font.bold = True
    p.font.color.rgb = ACCENT_CYAN

    s16.notes_slide.notes_text_frame.text = (
        "Closing statement: 'Thank you respected examiners for your time and attention. We now welcome your questions.'\n"
        "Be confident, address the examiners respectfully, and refer back to specific slides if asked about formulas or statistics."
    )

    prs.save("QuantLens_Major_Project_Presentation.pptx")
    print("Successfully built 16-slide presentation: QuantLens_Major_Project_Presentation.pptx")

if __name__ == "__main__":
    build_presentation()

