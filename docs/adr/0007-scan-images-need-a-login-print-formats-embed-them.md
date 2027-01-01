# Scan images need a login; print formats embed them

Supersedes ADR 0004. Scan images are for internal use only. The `scan_image` endpoint no longer allows guests: any logged-in user can load an image, including a supplier with a portal login, whose ASN page shows them. Because the response now depends on the session, it is cached as `private` instead of `public`, and as an internal API it has no rate limit. The 400 for a malformed code or unknown kind and the absence of database lookups are unchanged.

A PDF made for a guest (a document share link) or in a background job (a queued email) has no session, so wkhtmltopdf could not fetch the image, and the PDF would be created without it and with no error. Printed HTML therefore does not fetch it, except in Print Format Builder (beta) formats that use the URL:

- The app's print formats (`ASN Scan Codes`, `Gate Pass Scan Code`, `Purchase Receipt Scan Code`, `Subcontracting Receipt Scan Code`) call the Jinja method `scan_image_data_uri(code, kind)`, which draws the same PNG with the same validation and returns it as a `data:image/png;base64,...` URI.
- Any other print format, except a Builder (beta) one, may keep an `<img>` that points at the `scan_image` URL. The app's `pdf_body_html` hook renders the body through the hook before it, then swaps each such URL for its data URI. A URL with a malformed code or unknown kind is left as it is.

Desk form barcodes and the ASN portal page keep the URL, because a logged-in browser loads them.

## Considered Options

**Only the Jinja method.** Rejected. The site's own print formats (`Gate Pass`, `Purchase Receipt`, `Purchase Receipt Haridwar`, in the site-customisations repo) and any format a user builds would lose the image in emailed and shared PDFs until each one was rewritten.

**Restrict the endpoint by role or document permission.** Not done. The image reveals nothing the code does not already carry, so a login is enough.

## Consequences

Print Format Builder (beta) formats (`print_format_builder_beta = 1`) never reach `pdf_body_html`. Their Custom HTML blocks must call `scan_image_data_uri`, or the image is missing from PDFs made without a session.

A supplier's own invoice template, which is not rendered by this site, can no longer fetch an image.

Frappe runs only the last app's `pdf_body_html`. Ours calls the one registered before it, but an app installed after this one that registers its own without doing the same would skip ours, and URL-based print formats would lose the image in sessionless PDFs again.

A data URI makes each printed page a little bigger, since the PNG is inlined instead of fetched.
