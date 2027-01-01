# Scan images need a login or a signed URL

Supersedes ADR 0004. Scan images are for internal use only. A logged-in user, including a supplier with a portal login, can load any image from the `scan_image` endpoint; desk form barcodes and the ASN portal page build that plain URL in the browser. A Guest gets an image only from a URL this site signed, and is refused (403) otherwise. The response is cached as `private` instead of `public`, and as an internal API it has no rate limit. The 400 for a malformed code or unknown kind and the absence of database lookups are unchanged.

Print formats put the image in an `<img>` tag whose `src` comes from the Jinja method `scan_image_url(code, kind)`: the absolute URL, signed with Frappe's `get_signed_params` (an HMAC over the query string, keyed with the site secret). A PDF made for a document share link, or in a background job such as a queued email, has no session, so its renderer fetches the image as a Guest; the signature lets that fetch through. The endpoint checks the signature against the raw query string, not the merged form data, so no parameter can be added or changed. The app's four print formats (`ASN Scan Codes`, `Gate Pass Scan Code`, `Purchase Receipt Scan Code`, `Subcontracting Receipt Scan Code`) use it, and it is the one way print formats get scan images.

## Considered Options

**Embed the image in the printed HTML** (a Jinja method returning a data URI, plus a `pdf_body_html` hook that swapped URLs for data URIs). Rejected. It meant two approaches, one of them a hook in the render path of every print on the site, and Print Format Builder formats never reach `pdf_body_html`.

**Keep the endpoint public, like the bwip-js service the Sales Invoice formats use.** Rejected. Anyone could draw images for any code, which is what this decision ends.

**Login only.** Rejected. A PDF made without a session would show no image, and still be created with no error.

**Signed URLs that expire.** Not done. Frappe can send a print format as the HTML body of an email, and the recipient's mail client fetches the image days later. A leaked URL shows only the barcode or QR of one code, which the printed page already shows.

## Consequences

A supplier's own invoice template, which is not rendered by this site, can no longer fetch an image.

A print format that writes the URL by hand, such as the site's own `Gate Pass`, `Purchase Receipt` and `Purchase Receipt Haridwar` formats in the site-customisations repo, still prints the image for a logged-in user, but loses it in shared and emailed PDFs until it uses `scan_image_url`.

Rotating the site secret (`secret`, or the `encryption_key` when no `secret` is set) invalidates every signed URL already sent, so images in old HTML emails stop loading.
