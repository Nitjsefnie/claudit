---
name: claudit-doctrine-web
description: Use before changing how the pages load transcripts or echo an operator-set brand value, and before adding a page, an upload path or an API route that serves page content.
---

# claudit doctrine: the browser surface

What the pages may load and how operator-set values reach them.

## Backend is the only load path (SV-NO-LOCAL-UPLOAD)

No browser ingress for transcripts — no drag-drop, `FileReader`, zip
expansion or JSZip — no upload endpoint, and no server-side parsing of
operator-supplied jsonls. The only jsonls read come from R2, owned by
the same operator. Reintroduce none of them, file picker included.

`src/parser.js` is not dead code: `loadFromBackend()` parses
`/api/sessions/{id}/transcript` client-side via `parseTranscript` +
`computeSessionStats`, and the Token Breakdown panel prices rows via
`window.rateForModel`. It reads rates from `src/pricing.json`
(SV-RATE-DATA) and resolves them per SV-PARSER-SPEC.

## Brand values escape per context (SV-BRAND-ESCAPE)

`CLAUDIT_APP_NAME` / `CLAUDIT_APP_TITLE` / `CLAUDIT_APP_DESCRIPTION` / `CLAUDIT_APP_PRIVACY_NOTICE_URL`
are config, and config is hostile input. Each injection context has its
own function (html and script payload and the URL-attribute allow-list
in `backend/branding.py`, the export-filename slug in
`backend/api_export.py`); never hand-concatenate a brand value into a
page:

- HTML text/attributes (title, meta, logo, sign-in page): html-escape.
  `<title>` and `<meta>` are replaced before the injected script block
  in `public/index.html`, so the `count=1` substitutions hit the real
  elements.
- The `window.BRAND` script payload: script-context escaping, which
  also neutralises `</script>`, `<!--` and U+2028/U+2029 (raw ones are
  a JS string syntax error; `<!--` opens a legacy HTML-like comment).
- A URL attribute (the sign-in page's privacy-notice `href`):
  `branding.url_attr` — an allow-list, never a `javascript:`
  deny-list: after stripping the leading/trailing C0-controls-and-space
  the URL parser strips, only `http://`/`https://` or a site-relative
  path (leading `/`, not `//`) is accepted, returned already
  html-escaped for the double-quoted attribute. A refused value drops
  the link and logs a warning (a display-only setting must not fail
  startup or drop silently). Escaping alone cannot make a URL safe: the
  browser entity-decodes and strips whitespace before it reads the
  scheme.
- The export-PNG `Content-Disposition` filename: slugified to
  `[A-Za-z0-9._-]`.

A new surface echoing a brand value must route through one of these —
not a copy, not a new escape, never `f"{value}"`.
