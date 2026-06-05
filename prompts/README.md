# Prompt Profiles

Each JSON file in this folder defines one translation profile.

Required fields:

- `id`: stable lowercase id used by the app.
- `label`: display name shown in the UI.
- `description`: short explanation for humans.
- `temperature`: model temperature.
- `system_prompt`: system instruction. Supports `{target_language}`.
- `user_prompt_template`: user message template. Supports `{chapter_title}` and `{source_text}`.

Keep API keys out of this folder.

