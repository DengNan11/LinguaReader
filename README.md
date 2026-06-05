# LinguaReader

A local-first reader that translates selected EPUB, DOCX, and text-based PDF chapters into fluent target-language text.

## Run

1. Copy `.env.example` to `.env`.
2. Fill in `MIMO_API_KEY`.
3. Create or update the dedicated conda environment:

```powershell
conda env create -f environment.yml
```

If the environment already exists:

```powershell
conda env update -f environment.yml --prune
```

4. Start the app:

```powershell
conda activate lingua-reader
python app.py
```

Or:

```powershell
.\scripts\start.ps1
```

4. Open `http://127.0.0.1:8765`.

## Storage

The app stores local data in `data/`:

- `data/app.sqlite`: books, chapters, translations, segment status.
- `data/books/<book-id>/original.epub`: imported EPUB files.

API keys are read from `.env` and are not stored in SQLite.

## Features

- Import EPUB, DOCX, and text-based PDF files.
- Split novels by chapter and papers by the top two detected outline levels.
- Translate one selected chapter at a time.
- Stream translated segment groups as they complete.
- Select target language and prompt profile.
- Add book-specific glossary terms.
- Delete and reparse imported books.
- Download translated chapters or all translated chapters as DOCX files.

## Prompt Profiles

Translation prompts live in `prompts/`.

Built-in profiles:

- `prompts/novel.json`: fiction and narrative translation.
- `prompts/academic.json`: thesis, papers, and academic translation.

To add a new content type, add another JSON file in `prompts/` with the same fields:

```json
{
  "id": "technical",
  "label": "Technical",
  "description": "Technical documentation translation.",
  "temperature": 0.2,
  "system_prompt": "Translate into {target_language}...",
  "user_prompt_template": "Section: {chapter_title}\n\n{source_text}"
}
```

Do not commit real API keys. Put secrets in `.env`; keep `.env.example` as a blank template.
