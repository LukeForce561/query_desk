DARK_CSS = """
<style>
/* ═══════════════════════════════════════════════════════════════════════════
   DESIGN TOKENS — single source of truth for the entire app
   ═══════════════════════════════════════════════════════════════════════════ */
:root {
    /* Background layers (progressive depth) */
    --bg-base: #080b14;
    --bg-sidebar: #0b0f1a;
    --bg-elevated: #121826;
    --bg-hover: #1a2030;
    --bg-active: #1e2640;

    /* Borders */
    --border-subtle: #1a2030;
    --border-default: #283044;
    --border-focus: #6366f1;

    /* Text */
    --text-primary: #e8ecf6;
    --text-secondary: #9ba3b8;
    --text-muted: #64748b;

    /* Accents */
    --accent: #6366f1;
    --accent-hover: #5457e5;
    --accent-glow: rgba(99, 102, 241, 0.15);
    --accent-soft: rgba(99, 102, 241, 0.08);
    --success: #3ecf8e;
    --warning: #f5a623;
    --danger: #ef4444;

    /* Radii */
    --r-sm: 6px;
    --r-md: 8px;
    --r-lg: 12px;

    /* Transitions */
    --t: 0.15s cubic-bezier(0.4, 0, 0.2, 1);
}

@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

/* ═══════════════════════════════════════════════════════════════════════════
   BASE / TYPOGRAPHY
   ═══════════════════════════════════════════════════════════════════════════ */
* {
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
}

.stApp {
    background-color: var(--bg-base);
    background-image: radial-gradient(ellipse 80% 50% at 50% -20%, rgba(99,102,241,0.06), transparent);
}

.main > div {
    background-color: transparent;
    max-width: 920px;
    padding-top: 1rem;
}

h1, h2, h3 {
    color: var(--text-primary) !important;
    letter-spacing: -0.02em;
}

p { color: var(--text-secondary); }
a { color: var(--accent) !important; text-decoration: none; }
a:hover { text-decoration: underline; }

hr {
    border: none !important;
    border-top: 1px solid var(--border-subtle) !important;
    margin: 12px 0 !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   SIDEBAR
   ═══════════════════════════════════════════════════════════════════════════ */
section[data-testid="stSidebar"] {
    background-color: var(--bg-sidebar) !important;
    border-right: 1px solid var(--border-subtle) !important;
    width: 360px !important;
}

section[data-testid="stSidebar"] > div {
    padding-top: 0 !important;
}

section[data-testid="stSidebar"] .stMarkdown {
    color: var(--text-primary) !important;
}

.sidebar-brand {
    font-size: 20px;
    font-weight: 700;
    color: var(--text-primary);
    padding: 18px 20px 14px;
    border-bottom: 1px solid var(--border-subtle);
    margin-bottom: 4px;
    display: flex;
    align-items: center;
    gap: 10px;
    background: linear-gradient(180deg, var(--accent-soft), transparent);
}

.sidebar-brand span {
    background: linear-gradient(135deg, #818cf8, #6366f1);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    font-weight: 800;
}

.sidebar-section {
    color: var(--text-muted);
    font-size: 10px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    padding: 14px 8px 6px;
    margin-top: 4px;
}

/* ═══════════════════════════════════════════════════════════════════════════
   BUTTONS — primary / secondary / icon
   ═══════════════════════════════════════════════════════════════════════════ */
.stButton button {
    border-radius: var(--r-md) !important;
    font-size: 13px !important;
    font-weight: 500 !important;
    transition: all var(--t) !important;
    border: 1px solid transparent !important;
}

/* Primary — active item / key action */
.stButton button[kind="primary"] {
    background: linear-gradient(135deg, var(--accent), var(--accent-hover)) !important;
    color: white !important;
    border: none !important;
    box-shadow: 0 0 0 1px rgba(99,102,241,0.2), 0 2px 8px var(--accent-glow) !important;
}

.stButton button[kind="primary"]:hover {
    background: linear-gradient(135deg, var(--accent-hover), #4338ca) !important;
    box-shadow: 0 0 0 1px rgba(99,102,241,0.3), 0 4px 16px var(--accent-glow) !important;
    transform: translateY(-1px);
}

/* Secondary — the workhorse button (most rows use this) */
.stButton button[kind="secondary"] {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-default) !important;
    color: var(--text-primary) !important;
}

.stButton button[kind="secondary"]:hover {
    background-color: var(--bg-hover) !important;
    border-color: var(--accent) !important;
    color: white !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   FORM CONTROLS — inputs, selects, textareas, sliders
   ═══════════════════════════════════════════════════════════════════════════ */
.stTextInput label, .stSelectbox label, .stNumberInput label,
.stTextArea label, .stSlider label {
    color: var(--text-secondary) !important;
    font-size: 12px !important;
    font-weight: 500 !important;
}

.stTextInput input, .stSelectbox select, .stNumberInput input,
.stTextArea textarea {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-default) !important;
    border-radius: var(--r-md) !important;
    color: var(--text-primary) !important;
    font-size: 13px !important;
    transition: border-color var(--t), box-shadow var(--t) !important;
}

.stTextInput input:focus, .stSelectbox select:focus,
.stNumberInput input:focus, .stTextArea textarea:focus {
    border-color: var(--accent) !important;
    box-shadow: 0 0 0 3px var(--accent-glow) !important;
}

.stTextInput input::placeholder, .stTextArea textarea::placeholder {
    color: var(--text-muted) !important;
}

/* Selectbox dropdown */
.stSelectbox [data-baseweb="select"] > div {
    background-color: var(--bg-elevated) !important;
    border-color: var(--border-default) !important;
}

/* Slider */
.stSlider [data-baseweb="slider"] [role="slider"] {
    background-color: var(--accent) !important;
    border: 2px solid var(--bg-elevated) !important;
}

.stSlider [data-basewide="slider"] > div > div:first-child > div {
    background-color: var(--accent) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   CHECKBOXES & TOGGLES
   ═══════════════════════════════════════════════════════════════════════════ */
section[data-testid="stSidebar"] .stCheckbox label,
.stCheckbox label {
    color: var(--text-secondary) !important;
    font-size: 13px !important;
}

.stCheckbox [data-baseweb="checkbox"] > div {
    border-color: var(--border-default) !important;
    background-color: var(--bg-elevated) !important;
}

.stCheckbox [data-baseweb="checkbox"]:checked > div {
    background-color: var(--accent) !important;
    border-color: var(--accent) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   PILLS — segmented control (Active/Archived/All)
   ═══════════════════════════════════════════════════════════════════════════ */
[data-testid="stPills"] [role="radiogroup"] {
    gap: 2px !important;
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: var(--r-md) !important;
    padding: 2px !important;
}

[data-testid="stPills"] [role="radio"] {
    border-radius: var(--r-sm) !important;
    font-size: 12px !important;
    font-weight: 500 !important;
    color: var(--text-secondary) !important;
    transition: all var(--t) !important;
    border: none !important;
    background: transparent !important;
}

[data-testid="stPills"] [role="radio"]:hover {
    color: var(--text-primary) !important;
    background-color: var(--bg-hover) !important;
}

[data-testid="stPills"] [role="radio"][aria-checked="true"] {
    background: var(--accent) !important;
    color: white !important;
    box-shadow: 0 2px 6px var(--accent-glow) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   EXPANDERS — collapsible sections
   ═══════════════════════════════════════════════════════════════════════════ */
div[data-testid="stExpander"] {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: var(--r-lg) !important;
    overflow: hidden;
    transition: border-color var(--t) !important;
}

div[data-testid="stExpander"]:hover {
    border-color: var(--border-default) !important;
}

div[data-testid="stExpander"] summary {
    color: var(--text-primary) !important;
    font-weight: 600 !important;
    font-size: 13px !important;
    padding: 10px 16px !important;
    transition: background-color var(--t) !important;
}

div[data-testid="stExpander"] summary:hover {
    background-color: var(--bg-hover) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   TABS — Chat / Data / Tools
   ═══════════════════════════════════════════════════════════════════════════ */
[data-testid="stTabs"] [role="tablist"] {
    gap: 0 !important;
    background-color: var(--bg-elevated) !important;
    border-radius: var(--r-md) !important;
    padding: 3px !important;
    border: 1px solid var(--border-subtle) !important;
}

[data-testid="stTabs"] [role="tab"] {
    border-radius: var(--r-sm) !important;
    font-size: 12px !important;
    font-weight: 600 !important;
    color: var(--text-secondary) !important;
    padding: 6px 12px !important;
    transition: all var(--t) !important;
    border: none !important;
    background: transparent !important;
    margin: 0 !important;
}

[data-testid="stTabs"] [role="tab"]:hover {
    color: var(--text-primary) !important;
    background-color: var(--bg-hover) !important;
}

[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
    background: var(--accent) !important;
    color: white !important;
    box-shadow: 0 2px 6px var(--accent-glow) !important;
}

[data-testid="stTabs"] [data-baseweb="tab-highlight"] {
    display: none !important;
}

[data-testid="stTabs"] [data-baseweb="tab-border"] {
    display: none !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   CHAT AREA
   ═══════════════════════════════════════════════════════════════════════════ */
.stChatMessage {
    background-color: transparent !important;
    padding: 0 !important;
}

.stChatMessageContent {
    border-radius: 16px !important;
    padding: 12px 18px !important;
    font-size: 14px !important;
    line-height: 1.6 !important;
}

.stChatMessage[data-testid="chat-message-user"] .stChatMessageContent {
    background: linear-gradient(135deg, var(--accent), var(--accent-hover)) !important;
    color: white !important;
    border: none !important;
    margin-left: auto !important;
    max-width: 72% !important;
    border-bottom-right-radius: 4px !important;
    box-shadow: 0 2px 12px var(--accent-glow) !important;
}

.stChatMessage[data-testid="chat-message-assistant"] .stChatMessageContent {
    background-color: var(--bg-elevated) !important;
    color: var(--text-primary) !important;
    border: 1px solid var(--border-subtle) !important;
    margin-right: auto !important;
    max-width: 82% !important;
    border-bottom-left-radius: 4px !important;
}

/* Chat input */
.stChatInputContainer {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-default) !important;
    border-radius: var(--r-lg) !important;
    padding: 4px !important;
    box-shadow: 0 4px 24px rgba(0,0,0,0.3) !important;
}

.stChatInputContainer:focus-within {
    border-color: var(--accent) !important;
    box-shadow: 0 0 0 3px var(--accent-glow), 0 4px 24px rgba(0,0,0,0.3) !important;
}

.stChatInputContainer input {
    color: var(--text-primary) !important;
    background-color: transparent !important;
    font-size: 14px !important;
}

.stChatInputContainer input::placeholder {
    color: var(--text-muted) !important;
}

/* Tool call badges */
.tool-call-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: var(--bg-hover);
    border: 1px solid var(--border-default);
    border-radius: var(--r-sm);
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 500;
    color: var(--text-secondary);
    margin: 3px 0;
}

/* ═══════════════════════════════════════════════════════════════════════════
   DATAFRAMES
   ═══════════════════════════════════════════════════════════════════════════ */
.stDataFrame, div[data-testid="stDataFrame"] {
    background-color: var(--bg-elevated) !important;
    border-radius: var(--r-lg) !important;
    border: 1px solid var(--border-subtle) !important;
    overflow: hidden !important;
}

.stDataFrame table { font-size: 12px !important; }

.stDataFrame th {
    background-color: var(--bg-hover) !important;
    color: var(--text-secondary) !important;
    font-weight: 600 !important;
    font-size: 11px !important;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    padding: 8px 12px !important;
    border-bottom: 1px solid var(--border-default) !important;
}

.stDataFrame td {
    color: var(--text-primary) !important;
    padding: 6px 12px !important;
    border-bottom: 1px solid var(--border-subtle) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   ALERTS / TOASTS / STATUS
   ═══════════════════════════════════════════════════════════════════════════ */
.stAlert {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-default) !important;
    border-radius: var(--r-md) !important;
    color: var(--text-primary) !important;
}

.stToast {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-default) !important;
    border-radius: var(--r-md) !important;
    color: var(--text-primary) !important;
    box-shadow: 0 8px 32px rgba(0,0,0,0.4) !important;
}

/* Status widget */
[data-testid="stStatusWidget"] {
    background-color: var(--bg-elevated) !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: var(--r-lg) !important;
}

/* ═══════════════════════════════════════════════════════════════════════════
   CUSTOM ELEMENTS
   ═══════════════════════════════════════════════════════════════════════════ */
.bulk-bar {
    background: var(--accent-soft);
    border: 1px solid var(--accent);
    border-radius: var(--r-md);
    padding: 6px 12px;
    font-size: 12px;
    color: var(--text-primary);
    text-align: center;
    margin: 4px 0;
}

/* Chart type toggle buttons */
.chart-toggle {
    display: flex;
    gap: 4px;
    padding: 8px 0;
    flex-wrap: wrap;
}

.chart-toggle button {
    background: var(--bg-elevated);
    border: 1px solid var(--border-default);
    border-radius: var(--r-sm);
    padding: 4px 12px;
    font-size: 12px;
    color: var(--text-secondary);
    cursor: pointer;
    transition: all var(--t);
}

.chart-toggle button:hover, .chart-toggle button.active {
    background: var(--bg-hover);
    color: var(--text-primary);
    border-color: var(--accent);
}

/* ═══════════════════════════════════════════════════════════════════════════
   CAPTIONS — used for meta lines in conversation/model rows
   ═══════════════════════════════════════════════════════════════════════════ */
.stMarkdown p:only-child {
    line-height: 1.4;
}

/* ═══════════════════════════════════════════════════════════════════════════
   SCROLLBARS
   ═══════════════════════════════════════════════════════════════════════════ */
::-webkit-scrollbar { width: 6px; height: 6px; }
::-webkit-scrollbar-track { background: var(--bg-sidebar); }
::-webkit-scrollbar-thumb {
    background: var(--border-default);
    border-radius: 3px;
}
::-webkit-scrollbar-thumb:hover { background: #3a4258; }

/* ═══════════════════════════════════════════════════════════════════════════
   RESPONSIVE
   ═══════════════════════════════════════════════════════════════════════════ */
@media (max-width: 768px) {
    section[data-testid="stSidebar"] { width: 280px !important; }
    .stChatMessage[data-testid="chat-message-user"] .stChatMessageContent,
    .stChatMessage[data-testid="chat-message-assistant"] .stChatMessageContent {
        max-width: 92% !important;
    }
}

/* ═══════════════════════════════════════════════════════════════════════════
   ACCESSIBILITY
   ═══════════════════════════════════════════════════════════════════════════ */
*:focus-visible {
    outline: 2px solid var(--accent) !important;
    outline-offset: 2px !important;
}

@keyframes spin { to { transform: rotate(360deg); } }

@media (prefers-reduced-motion: reduce) {
    * { transition: none !important; animation: none !important; }
    .tool-call-badge .spinner { animation: none !important; }
}
</style>
"""
