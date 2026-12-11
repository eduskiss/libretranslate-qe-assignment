"""JSON schemas for response contracts (structure only, never translated content)."""

TRANSLATE_OK = {
    "type": "object",
    "required": ["translatedText"],
    "properties": {"translatedText": {"type": "string"}},
}

ERROR = {
    "type": "object",
    "required": ["error"],
    "properties": {"error": {"type": "string", "minLength": 1}},
}

LANGUAGES = {
    "type": "array",
    "minItems": 1,
    "items": {
        "type": "object",
        "required": ["code", "name", "targets"],
        "properties": {
            "code": {"type": "string"},
            "name": {"type": "string"},
            "targets": {"type": "array", "items": {"type": "string"}},
        },
    },
}

HEALTH = {
    "type": "object",
    "required": ["status"],
    "properties": {"status": {"type": "string"}},
}

TRANSLATE_FILE_OK = {
    "type": "object",
    "required": ["translatedFileUrl"],
    "properties": {"translatedFileUrl": {"type": "string", "pattern": "/download_file/"}},
}
