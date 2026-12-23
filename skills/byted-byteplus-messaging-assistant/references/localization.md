# Page language

All six private forms support English and Chinese. Pass `--locale en` for English or
`--locale zh-CN` for Chinese when opening a form. The default is English; the page also provides
a language selector. Other locale values currently select Chinese.

Interface language is separate from message content and template languages. Changing it does not
translate customer text, resource names, variable values, recipient files or API responses.
Display labels may be translated, while the submitted native identifiers and values stay unchanged.

Switching page language preserves entered values, selected resources, scheduled instants, previews
and confirmation state. It does not upload media or recipients, refresh resources, or submit an
operation. Existing validation messages switch language with the page.

The required UI libraries and language catalogs are bundled locally. Pages do not require an online
translation service; emoji previews use native glyphs. The host agent and customer determine the
conversation language independently of the page locale.
