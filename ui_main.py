from PyQt5.QtWidgets import QFrame, QVBoxLayout, QLabel
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QDropEvent, QDragEnterEvent, QColor


class DropZone(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(80)
        self.setStyleSheet("""
            QFrame {
                border: 2px dashed #FF7D00;
                border-radius: 8px;
                background-color: #2D2D2D;
            }
            QLabel {
                color: #999999;
                font-size: 14px;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)

        self.label = QLabel("将 .ma/.mb 文件拖放到此处，或点击\"添加文件\"按钮")
        self.label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.label)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setStyleSheet("""
                QFrame {
                    border: 2px dashed #FFAA00;
                    border-radius: 8px;
                    background-color: #3D3D3D;
                }
                QLabel {
                    color: #FF7D00;
                    font-size: 14px;
                }
            """)

    def dragLeaveEvent(self, event):
        self.setStyleSheet("""
            QFrame {
                border: 2px dashed #FF7D00;
                border-radius: 8px;
                background-color: #2D2D2D;
            }
            QLabel {
                color: #999999;
                font-size: 14px;
            }
        """)

    def dropEvent(self, event: QDropEvent):
        self.setStyleSheet("""
            QFrame {
                border: 2px dashed #FF7D00;
                border-radius: 8px;
                background-color: #2D2D2D;
            }
            QLabel {
                color: #999999;
                font-size: 14px;
            }
        """)


class UIHelper:
    COLORS = {
        'primary_bg': '#1E1E1E',
        'secondary_bg': '#2D2D2D',
        'accent': '#FF7D00',
        'accent_hover': '#FF9911',
        'text': '#FFFFFF',
        'text_secondary': '#CCCCCC',
        'error': '#D93025',
        'success': '#4CAF50',
        'warning': '#FF9800',
        'border': '#444444'
    }

    @staticmethod
    def get_stylesheet() -> str:
        return f"""
            QWidget {{
                background-color: {UIHelper.COLORS['primary_bg']};
                color: {UIHelper.COLORS['text']};
                font-family: 'Segoe UI', Arial, sans-serif;
                font-size: 12px;
            }}

            QMainWindow {{
                background-color: {UIHelper.COLORS['primary_bg']};
            }}

            QLabel {{
                color: {UIHelper.COLORS['text_secondary']};
                background-color: transparent;
            }}

            QTableWidget {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: 1px solid {UIHelper.COLORS['border']};
                gridline-color: {UIHelper.COLORS['border']};
                selection-background-color: {UIHelper.COLORS['accent']};
                selection-color: {UIHelper.COLORS['text']};
            }}

            QTableWidget::item {{
                padding: 5px;
            }}

            QTableWidget::item:selected {{
                background-color: {UIHelper.COLORS['accent']};
            }}

            QHeaderView::section {{
                background-color: #3D3D3D;
                color: {UIHelper.COLORS['text']};
                padding: 8px;
                border: 1px solid {UIHelper.COLORS['border']};
                font-weight: bold;
            }}

            QPushButton {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 4px;
                padding: 8px 16px;
                min-height: 20px;
            }}

            QPushButton:hover {{
                background-color: #3D3D3D;
                border-color: {UIHelper.COLORS['accent']};
            }}

            QPushButton:pressed {{
                background-color: #4D4D4D;
            }}

            QPushButton:disabled {{
                background-color: #2D2D2D;
                color: #666666;
                border-color: #333333;
            }}

            #startButton {{
                background-color: {UIHelper.COLORS['success']};
                color: white;
                font-weight: bold;
                border: none;
            }}

            #startButton:hover {{
                background-color: #5CBF60;
            }}

            #pauseButton {{
                background-color: {UIHelper.COLORS['warning']};
                color: white;
                font-weight: bold;
                border: none;
            }}

            #pauseButton:hover {{
                background-color: #FFB020;
            }}

            #stopButton {{
                background-color: {UIHelper.COLORS['error']};
                color: white;
                font-weight: bold;
                border: none;
            }}

            #stopButton:hover {{
                background-color: #E93030;
            }}

            QLineEdit {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 4px;
                padding: 6px 10px;
            }}

            QLineEdit:focus {{
                border-color: {UIHelper.COLORS['accent']};
            }}

            QComboBox {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 4px;
                padding: 6px 10px;
            }}

            QComboBox:hover {{
                border-color: {UIHelper.COLORS['accent']};
            }}

            QComboBox::drop-down {{
                border: none;
                width: 20px;
            }}

            QComboBox::down-arrow {{
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-top: 5px solid {UIHelper.COLORS['text_secondary']};
                margin-right: 10px;
            }}

            QComboBox QAbstractItemView {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: none;
                selection-background-color: {UIHelper.COLORS['accent']};
                selection-color: {UIHelper.COLORS['text']};
                outline: none;
            }}

            QCheckBox {{
                color: {UIHelper.COLORS['text_secondary']};
                spacing: 8px;
            }}

            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 3px;
                background-color: {UIHelper.COLORS['secondary_bg']};
            }}

            QCheckBox::indicator:checked {{
                background-color: {UIHelper.COLORS['accent']};
                border-color: {UIHelper.COLORS['accent']};
            }}

            QProgressBar {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 4px;
                text-align: center;
                color: {UIHelper.COLORS['text']};
                height: 25px;
            }}

            QProgressBar::chunk {{
                background-color: {UIHelper.COLORS['accent']};
                border-radius: 3px;
            }}

            QPlainTextEdit {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                color: {UIHelper.COLORS['text']};
                border: 1px solid {UIHelper.COLORS['border']};
                border-radius: 4px;
                padding: 5px;
            }}

            QSplitter::handle {{
                background-color: {UIHelper.COLORS['border']};
            }}

            QScrollBar:vertical {{
                background-color: {UIHelper.COLORS['primary_bg']};
                width: 12px;
                border-radius: 6px;
            }}

            QScrollBar::handle:vertical {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                border-radius: 5px;
                min-height: 20px;
            }}

            QScrollBar::handle:vertical:hover {{
                background-color: #4D4D4D;
            }}

            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}

            QScrollBar:horizontal {{
                background-color: {UIHelper.COLORS['primary_bg']};
                height: 12px;
                border-radius: 6px;
            }}

            QScrollBar::handle:horizontal {{
                background-color: {UIHelper.COLORS['secondary_bg']};
                border-radius: 5px;
                min-width: 20px;
            }}

            QScrollBar::handle:horizontal:hover {{
                background-color: #4D4D4D;
            }}

            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
            }}
        """

    @staticmethod
    def get_status_color(status: str) -> QColor:
        status_colors = {
            '等待中': QColor('#FF9800'),
            '解析中': QColor('#4FC3F7'),
            '待确认': QColor('#FFD54F'),
            '渲染中': QColor('#FF7D00'),
            '完成': QColor('#4CAF50'),
            '失败': QColor('#D93025'),
            '已停止': QColor('#757575'),
            '暂停': QColor('#9E9E9E'),
            '超时': QColor('#F44336'),
            '跳过': QColor('#607D8B'),
            '优先帧完成': QColor('#FF9800'),
        }
        return status_colors.get(status, QColor('#FFFFFF'))
