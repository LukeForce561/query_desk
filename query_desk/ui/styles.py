DARK_CSS = """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

    * {
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
    }

    .stApp {
        background-color: #020617;
    }

    .main > div {
        background-color: #020617;
    }

    .stChatMessage {
        background-color: transparent !important;
        padding: 0 !important;
    }

    .stChatMessageContent {
        border-radius: 18px !important;
        padding: 12px 18px !important;
        font-size: 15px !important;
        line-height: 1.6 !important;
    }

    .stChatMessage[data-testid="chat-message-user"] .stChatMessageContent {
        background: linear-gradient(135deg, #6366f1 0%, #4f46e5 100%) !important;
        color: #f8fafc !important;
        border: none !important;
        margin-left: auto !important;
        max-width: 75% !important;
        border-bottom-right-radius: 6px !important;
    }

    .stChatMessage[data-testid="chat-message-assistant"] .stChatMessageContent {
        background-color: #1e293b !important;
        color: #f8fafc !important;
        border: 1px solid #334155 !important;
        margin-right: auto !important;
        max-width: 85% !important;
        border-bottom-left-radius: 6px !important;
    }

    .stChatInputContainer {
        background-color: #0f172a !important;
        border: 1px solid #334155 !important;
        border-radius: 12px !important;
        padding: 4px !important;
    }

    .stChatInputContainer:focus-within {
        border-color: #6366f1 !important;
        box-shadow: 0 0 0 2px rgba(99,102,241,0.2) !important;
    }

    .stChatInputContainer input {
        color: #f8fafc !important;
        background-color: transparent !important;
        font-size: 15px !important;
    }

    .stChatInputContainer input::placeholder {
        color: #64748b !important;
    }

    section[data-testid="stSidebar"] {
        background-color: #0f172a !important;
        border-right: 1px solid #1e293b !important;
        width: 280px !important;
    }

    section[data-testid="stSidebar"] .stMarkdown {
        color: #f8fafc !important;
    }

    .stSidebarNav {
        background-color: #0f172a !important;
    }

    .sidebar-brand {
        font-size: 22px;
        font-weight: 700;
        color: #f8fafc;
        padding: 16px 20px;
        border-bottom: 1px solid #1e293b;
        margin-bottom: 8px;
        display: flex;
        align-items: center;
        gap: 10px;
    }

    .sidebar-brand span {
        background: linear-gradient(135deg, #6366f1, #8b5cf6);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        font-weight: 800;
    }

    .sidebar-section {
        color: #94a3b8;
        font-size: 11px;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        padding: 16px 20px 8px;
    }

    .stButton button {
        border-radius: 8px !important;
        font-size: 13px !important;
        font-weight: 500 !important;
        transition: all 0.15s ease !important;
    }

    .stButton button[kind="primary"] {
        background: linear-gradient(135deg, #6366f1, #4f46e5) !important;
        color: white !important;
        border: none !important;
    }

    .stButton button[kind="primary"]:hover {
        background: linear-gradient(135deg, #4f46e5, #4338ca) !important;
        box-shadow: 0 4px 12px rgba(99,102,241,0.3) !important;
    }

    div[data-testid="stExpander"] {
        background-color: #0f172a !important;
        border: 1px solid #1e293b !important;
        border-radius: 10px !important;
    }

    div[data-testid="stExpander"] summary {
        color: #f8fafc !important;
        font-weight: 500 !important;
    }

    .stDataFrame {
        background-color: #0f172a !important;
        border-radius: 10px !important;
        border: 1px solid #334155 !important;
        overflow: hidden !important;
    }

    .stDataFrame table {
        font-size: 13px !important;
    }

    .stDataFrame th {
        background-color: #1e293b !important;
        color: #94a3b8 !important;
        font-weight: 600 !important;
        padding: 8px 12px !important;
        border-bottom: 1px solid #334155 !important;
    }

    .stDataFrame td {
        color: #f8fafc !important;
        padding: 6px 12px !important;
        border-bottom: 1px solid #1e293b !important;
    }

    .sql-container {
        background-color: #0f172a;
        border: 1px solid #334155;
        border-radius: 10px;
        overflow: hidden;
        margin: 8px 0;
    }

    .sql-header {
        background-color: #1e293b;
        padding: 8px 14px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        border-bottom: 1px solid #334155;
        font-size: 12px;
        font-weight: 600;
        color: #94a3b8;
    }

    .sql-header .copy-btn {
        cursor: pointer;
        padding: 2px 8px;
        border-radius: 4px;
        background: #334155;
        color: #94a3b8;
        border: none;
        font-size: 12px;
    }

    .sql-header .copy-btn:hover {
        background: #475569;
        color: #f8fafc;
    }

    .sql-body {
        padding: 12px 14px;
        font-family: Menlo, Monaco, 'Courier New', monospace;
        font-size: 13.5px;
        color: #e2e8f0;
        overflow-x: auto;
        white-space: pre-wrap;
    }

    .tool-call-badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 6px;
        padding: 4px 10px;
        font-size: 12px;
        color: #94a3b8;
        margin: 4px 0;
    }

    .tool-call-badge .spinner {
        width: 12px;
        height: 12px;
        border: 2px solid #334155;
        border-top-color: #6366f1;
        border-radius: 50%;
        animation: spin 0.8s linear infinite;
    }

    @keyframes spin {
        to { transform: rotate(360deg); }
    }

    .status-badge {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 4px;
        font-size: 11px;
        font-weight: 600;
    }

    .status-success { background: rgba(16,185,129,0.15); color: #10b981; }
    .status-warning { background: rgba(245,158,11,0.15); color: #f59e0b; }
    .status-error { background: rgba(239,68,68,0.15); color: #ef4444; }

    .chart-toggle {
        display: flex;
        gap: 4px;
        padding: 8px 0;
        flex-wrap: wrap;
    }

    .chart-toggle button {
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 6px;
        padding: 4px 12px;
        font-size: 12px;
        color: #94a3b8;
        cursor: pointer;
        transition: all 0.15s;
    }

    .chart-toggle button:hover, .chart-toggle button.active {
        background: #334155;
        color: #f8fafc;
        border-color: #6366f1;
    }

    .stToast {
        background-color: #0f172a !important;
        border: 1px solid #334155 !important;
        border-radius: 10px !important;
        color: #f8fafc !important;
    }

    .stTextInput label, .stSelectbox label, .stNumberInput label {
        color: #94a3b8 !important;
        font-size: 13px !important;
        font-weight: 500 !important;
    }

    .stTextInput input, .stSelectbox select, .stNumberInput input {
        background-color: #1e293b !important;
        border: 1px solid #334155 !important;
        border-radius: 8px !important;
        color: #f8fafc !important;
    }

    .stTextInput input:focus, .stSelectbox select:focus, .stNumberInput input:focus {
        border-color: #6366f1 !important;
        box-shadow: 0 0 0 2px rgba(99,102,241,0.2) !important;
    }

    section[data-testid="stSidebar"] .stCheckbox label {
        color: #cbd5e1 !important;
    }

    h1, h2, h3 {
        color: #f8fafc !important;
    }

    p {
        color: #cbd5e1;
    }

    a {
        color: #6366f1 !important;
    }

    hr {
        border-color: #1e293b !important;
    }

    /* Tooltip for connection status */
    .conn-status {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        display: inline-block;
        margin-right: 6px;
    }

    .conn-status.online { background-color: #10b981; }
    .conn-status.offline { background-color: #ef4444; }

    .stAlert {
        background-color: #1e293b !important;
        border: 1px solid #334155 !important;
        color: #f8fafc !important;
    }

    /* Scrollbar styling */
    ::-webkit-scrollbar {
        width: 6px;
        height: 6px;
    }

    ::-webkit-scrollbar-track {
        background: #0f172a;
    }

    ::-webkit-scrollbar-thumb {
        background: #334155;
        border-radius: 3px;
    }

    ::-webkit-scrollbar-thumb:hover {
        background: #475569;
    }
</style>
"""
