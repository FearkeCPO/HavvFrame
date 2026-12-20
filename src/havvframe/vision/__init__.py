"""Screen capture, Windows OCR and reward recognition."""
from .capture import ENV_CAPTURE_DIR, capture_dir_from_env, save_debug_capture
from .layout_detect import CardDetection, detect_cards
from .ocr import OcrError, OcrResult, TesseractOcr, WindowsOcr, create_ocr, preprocess_card
from .reward_parser import RewardRecognizer
from .screen import (
    REF_CARD_WIDTH,
    REF_COLUMN_X,
    REF_HEIGHT,
    REF_PLATE_HEIGHT,
    REF_PLATE_TOP,
    REF_ROI_Y,
    REF_STEP,
    REF_WIDTH,
    ScreenLayout,
    capture_screen,
    classify_aspect,
    primary_screen_size,
)
from .ui_scale import (
    ENV_UI_SCALE,
    UI_SCALE_KEY,
    UiScaleInfo,
    current_ui_scale,
    normalize_ui_scale,
    read_ui_scale,
    resolve_ui_scale,
)

__all__ = [
    "OcrError",
    "OcrResult",
    "WindowsOcr",
    "TesseractOcr",
    "create_ocr",
    "preprocess_card",
    "RewardRecognizer",
    "ScreenLayout",
    "capture_screen",
    "primary_screen_size",
    "classify_aspect",
    "detect_cards",
    "CardDetection",
    "ENV_CAPTURE_DIR",
    "capture_dir_from_env",
    "save_debug_capture",
    "UiScaleInfo",
    "read_ui_scale",
    "resolve_ui_scale",
    "current_ui_scale",
    "normalize_ui_scale",
    "ENV_UI_SCALE",
    "UI_SCALE_KEY",
    "REF_WIDTH",
    "REF_HEIGHT",
    "REF_COLUMN_X",
    "REF_ROI_Y",
    "REF_PLATE_TOP",
    "REF_PLATE_HEIGHT",
    "REF_STEP",
    "REF_CARD_WIDTH",
]
