# Scan images need a login; print formats embed them

Supersedes ADR 0004. Scan images are for internal use only. The `scan_image` endpoint no longer allows guests: any logged-in user can load an image, including a supplier with a portal login, whose ASN page shows them; desk form barcodes and the ASN portal page load it in a logged-in browser. The response is cached as `private` instead of `public`, and as an internal API it has no rate limit. The 400 for a malformed code or unknown kind and the absence of database lookups are unchanged.

Print formats never fetch the image. They put `<img src="{{ scan_image_src(code, kind) }}">` in the page: the Jinja method draws the same PNG with the same validation and returns it as a `data:image/png;base64,...` URI. The app's four print formats (`ASN Scan Codes`, `Gate Pass Scan Code`, `Purchase Receipt Scan Code`, `Subcontracting Receipt Scan Code`) use it, and it is the one way print formats get scan images. So the image is in every PDF, whether a logged-in user, a document share link or a background job such as a queued email made it, and whichever PDF generator the site uses.

## Considered Options

**Signed URLs to the endpoint, which a Guest may load.** Rejected. v16's Chrome and PlutoPrint PDF generators never fetch a URL on the site's own host unless it is a file on disk or a File record, so the image would be missing from their PDFs with no error. Pinning formats to wkhtmltopdf would only last until Frappe removes it in v17.

**A `pdf_body_html` hook that swaps `scan_image` URLs in printed HTML for data URIs.** Rejected. It puts a hook in the render path of every print on the site, and Print Format Builder formats never reach `pdf_body_html`.

**Keep the endpoint public, like the bwip-js service the Sales Invoice formats use.** Rejected. Anyone could draw images for any code, which is what this decision ends.

## Consequences

A supplier's own invoice template, which is not rendered by this site, can no longer fetch an image.

A print format that writes the `scan_image` URL by hand, such as the site's own `Gate Pass`, `Purchase Receipt` and `Purchase Receipt Haridwar` formats in the site-customisations repo, still prints the image when a logged-in user prints it with wkhtmltopdf. It loses the image in shared and emailed PDFs, and in every PDF made by v16's Chrome or PlutoPrint generator, until it uses `scan_image_src`.

A data URI makes each printed page a little bigger, since the PNG is inlined instead of fetched.
