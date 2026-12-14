# -*- coding: utf-8 -*-
"""微信 4.x 桌面版界面上要用到的窗口类名、控件 ID、按钮名，集中放在这一处。

微信改版后界面变了，通常只要改这个文件（用 Windows SDK 的 inspect.exe 或 uiautomation 看新名字）。
按微信 4.x（2026 年 12 月）实测。
"""

# 主窗口：Qt 窗口类名和标题
MAIN_CLASS = "Qt51514QWindowIcon"
MAIN_TITLES = ("WeChat", "微信")

# 当前会话标题的控件 AutomationId
TITLE_AID = ("content_view.top_content_view.title_h_view.left_v_view.left_content_v_view."
             "left_ui_.big_title_line_h_view.current_chat_name_label")

# 会话列表里某个会话的 AutomationId 前缀（后面接会话名）
SESSION_ITEM_PREFIX = "session_item_"

# 聊天消息列表、输入框
MESSAGE_LIST_AID = "chat_message_list"
UNREAD_BAR_CLASS = "mmui::UnreadBarView"   # 聊天页没滚到底、下面有新消息时出现的「N条新消息」按钮
INPUT_AID = "chat_input_field"

# 「发送」按钮
SEND_BUTTON_CLASS = "mmui::XOutlineButton"
SEND_BUTTON_NAME = "发送"

# 从「发语音」切回打字的按钮名（按住发语音之后输入框可能不在）
KEYBOARD_BUTTON_NAMES = ("切换到键盘", "切换到键盘输入", "切换到输入文字", "键盘")

# 语音通话：工具栏按钮、弹出菜单窗口、菜单项
VOIP_BUTTON_AID = "voip_button"
VOIP_BUTTON_NAME = "语音通话"
VOIP_MENU_CLASS_TITLE = ("Qt51514QWindowToolSaveBits", "Weixin")
VOIP_MENU_ITEM = "语音通话"

# 通话窗口标题里会出现的字（判断是否在通话）
CALL_WINDOW_MARKS = ("音视频通话",)
# 通话窗口：标题／类名里的标记（来电是右下角小窗，Win32 标题和主窗口一样，要看 UIA 类名里的 VOIP）
VOIP_CLASS_MARK = "VOIP"
VOIP_TITLE_MARKS = ("语音通话", "视频通话", "正在呼叫")
CALL_HANGUP_NAMES = ("挂断", "Hang Up", "结束")
CALL_CANCEL_NAMES = ("取消", "Cancel")
CALL_ACCEPT_NAMES = ("接听", "Accept")
CALL_VIDEO_WORD = "视频"
CALL_VOICE_WORD = "语音"
FILE_HELPER_NAME = "文件传输助手"
# 聊天页上微信自己记的通话结果（「语音通话 通话时长 01:08」「语音通话 对方已拒绝」……）
CALL_RECORD_PREFIX = "语音通话"
CALL_RECORD_DURATION = "通话时长"
CALL_RECORD_KINDS = (("拒绝", "declined"), ("无应答", "no_answer"), ("未接", "no_answer"),
                     ("忙线", "busy"), ("取消", "cancelled"))

# 语音条：按住发语音的按钮、录音预览条上的按钮、右键菜单里的「转文字」
VOICE_BUTTON_NAME = "发语音 ( 按住右 Alt )"
VOICE_PREVIEW_SEND = "发送语音"
VOICE_PREVIEW_PLAY = "播放录音"
VOICE_PREVIEW_CANCEL = "取消"
VOICE_RECORD_VIEW_CLASS = "mmui::ChatVoiceRecordView"
TRANSCRIBE_NAMES = ("转文字", "转为文字", "语音转文字", "转换为文字", "Convert to Text", "Convert to text", "Transcribe")
TRANSCRIBE_BUSY_NAMES = ("转换中", "转换失败")
POPUP_TITLES = ("Weixin", "WeChat", "微信", "")

# 消息气泡上表示没发出去的前缀（后面跟一个空格），只有本机发的消息会出现
FAILED_SEND_PREFIXES = ("发送失败", "發送失敗")
UPLOADING_MARK = "上传中"
IMAGE_ITEM_NAME = "图片"
