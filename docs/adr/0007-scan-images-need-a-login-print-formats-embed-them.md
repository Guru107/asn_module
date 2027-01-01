# Scan images need a login; print formats embed them

Supersedes ADR 0004. Scan images are for internal use only. The `scan_image` endpoint no longer allows guests: any logged-in user can load an image, including a supplier with a portal login, whose ASN page shows them. Because the response now depends on the session, it is cached as `private` instead of `public`. The rate limit, the 400 for a malformed code or unknown kind, and the absence of database lookups are unchanged.

The app's print formats (`ASN Scan Codes`, `Gate Pass Scan Code`, `Purchase Receipt Scan Code`, `Subcontracting Receipt Scan Code`) no longer point at the URL. They call the Jinja method `scan_image_data_uri(code, kind)`, which draws the same PNG with the same validation and returns it as a `data:image/png;base64,...` URI. Desk form barcodes and the ASN portal page keep the URL, because a logged-in browser loads them.

## Considered Options

**Keep the URL in print formats.** Rejected. Frappe gives wkhtmltopdf the `sid` of the user who asks for the PDF, so a logged-in print still works, but a PDF made for a guest (a document share link) or in a background job (a queued email) has no session. Its image is left out, and the PDF is still created with no error.

**Restrict the endpoint by role or document permission.** Not done. The image reveals nothing the code does not already carry, so a login is enough.

## Consequences

A supplier's own invoice template, which is not rendered by this site, can no longer fetch an image.

The site's own print formats that point at the URL (`Gate Pass`, `Purchase Receipt`, `Purchase Receipt Haridwar`, in the site-customisations repo) still print the barcode for a logged-in user, but lose it in emailed and shared PDFs until they use `scan_image_data_uri`.

A data URI makes each printed page a little bigger, since the PNG is inlined instead of fetched.
