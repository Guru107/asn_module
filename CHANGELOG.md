# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.5.0] - 2027-01-01

### Added

- An ASN has a **Calculated Amount** checkbox, ticked by default. While it is ticked, Supplier Invoice Amount is read-only and is calculated from each line's quantity and rate plus the Purchase Order's taxes, whether the ASN is saved from the desk, the portal, bulk upload or the API. Untick it to type the amount. A Job ASN, or one with no line rate, unticks it by itself, and a saved untick stays unticked.
- Submitting an ASN whose typed Supplier Invoice Amount differs from the calculated amount asks first, and the question shows both amounts.
- Print formats can show a Scan Code image with `{{ scan_image_src(code, kind) }}`, where kind is `barcode` or `qr`. The image is put in the page itself, so it shows in every PDF.

### Fixed

- The ASN Scan Codes, Gate Pass Scan Code, Purchase Receipt Scan Code and Subcontracting Receipt Scan Code print formats show their images in PDFs made by Frappe 16's Chrome and PlutoPrint generators, and in emailed, shared and background-job PDFs. The images were missing from the Chrome and PlutoPrint PDFs before.
- On a new desk ASN with a Subcontracting Order, rates and Supplier Invoice Amount show the currency of the order's company as soon as the order is picked. Until the first save they showed the site's default currency.

### Security

- Scan Code barcodes and QR codes can no longer be drawn by someone who isn't logged in: the `scan_image` endpoint refuses guests. Logged-in users, including suppliers on the portal, still see them on desk forms and the ASN portal page. The endpoint no longer has a rate limit. A print format that links to `scan_image` itself loses its image in emailed, shared and Chrome or PlutoPrint PDFs: change it to use `scan_image_src`.

## [1.4.0] - 2026-12-29

### Added

- Each ASN Line shows its Order Row: the row number of its order line on the Purchase Order or Subcontracting Order. It is filled on every save, from the desk, the portal or bulk upload. Lines saved before this change show it blank until they are saved again.
- ASN bulk upload has an optional `batch_no` column, for Purchase Order items tracked by batch. Rows for one order line with different batches become separate ASN Lines, each with its own quantity. A batch on any other item, or on a Subcontracting Order row, is refused.
- The supplier portal's single-ASN form takes a batch for items tracked by batch, and the **+** button next to it splits the order line into another batch.
- On the desk ASN form, picking an item tracked by batch again splits its Purchase Order line: the new line takes the quantity the others leave.
- The desk forms of ASN, Purchase Receipt, Subcontracting Receipt and Gate Pass show the barcode of their Scan Code once submitted, so it can be scanned from the screen.

### Changed

- On the desk ASN form, picking a Purchase Order or Subcontracting Order no longer adds a line for every open order line. Pick the order, then pick the item from a list of that order's items with Remaining Qty left. The line takes its UOM, rate and quantity from the order line, and a new line starts with the order of the line above.
- An ASN with two lines on one Purchase Order line is refused unless their batch numbers differ. An existing draft with such lines must be fixed before it can be saved or submitted.
- An ASN line with a batch is refused on every save when its item is not tracked by batch, or when it is on a Subcontracting Order.
- Scanning a code opens the document that already exists for it. A Received or Closed ASN opens its submitted receipt, and a code whose document was cancelled opens the one that replaced it. These scans were refused before. A partly invoiced receipt still gets an invoice for the rest.
- Recent Scans on the Scan Station shows the document's type and name for each scan, and opens the document in a new browser tab. The station stays open and ready for the next scan. A failed scan names the scanned document, if the code is known, and is no longer a link.
- A scan in the Ctrl+Shift+S dialog opens its document in a new browser tab instead of replacing the current page. If the browser blocks the tab, a message says so and has the link: allow pop-ups for the site on scanning computers.

### Fixed

- On the supplier portal, errors on the single-ASN form and the bulk upload no longer show their row number twice ("Manual row 2: Manual row 2: …").
- A Material ASN whose line names a batch that does not exist yet can now be received. Making the Purchase Receipt creates the Batch. A batch that belongs to another item is refused, and the message names the row, the batch and both items.
- Bulk upload refuses an LR number, transporter name, vehicle number or driver contact that is too long before it creates anything. On the portal it stopped the upload partway before.
- Scanning a Subcontracting Receipt whose Purchase Receipt was already submitted by hand no longer makes a second one.

## [1.3.0] - 2026-12-26

### Added

- Suppliers can delete their own draft ASNs on the portal, which frees the quantity and the supplier invoice number.
- ASN bulk upload needs only the supplier invoice number, the order number and the item code. UOM, rate and quantity come from the order. Other columns can be blank or left out, in any order. Files made from the old template still work.
- ASN bulk upload accepts Subcontracting Orders, in the new `subcontracting_order` column.

### Changed

- An ASN can be saved as a draft without a vehicle number. Submit still requires it.
- An ASN with a supplier invoice amount of 0 can no longer be submitted.
- The portal ASN list shows all of the supplier's drafts first, then their newest 50 other ASNs.
- ASN bulk upload creates draft ASNs to review and submit, on the portal and the desk. It no longer submits them.
- An item repeated in one invoice, or a quantity larger than what is left on the order line, no longer refuses the bulk upload. The draft gets one line with quantity 0 and the upload shows a warning.
- A stock cap breach no longer refuses a bulk upload. The result (the email on the portal, the dialog on the desk) shows a warning, and submitting the draft is still blocked.

## [1.2.0] - 2026-12-21

### Added

- Print format **Subcontracting Receipt Scan Code**.

### Changed

- A Purchase Receipt made from a Job ASN's Subcontracting Receipt links back to the ASN. A Purchase Invoice made by scanning that receipt does too, and takes the ASN's supplier invoice number and date.
- A Gate Pass linked to an ASN can be submitted only when its lines and quantities are exactly the ASN's. Record a shortage on the receipt instead of the Gate Pass.
- A Gate Pass linked to an ASN hides **Get Items** and does not let rows be added. Its rows come from the ASN.
- Two Gate Pass rows on one ASN line are refused when the Gate Pass is submitted, no longer when it is saved.

### Removed

- Scan Codes on the Subcontracting Order and the Send to Subcontractor entry. Scanning the entry opened a Subcontracting Receipt with no ASN and no Gate Pass. Scanning now starts at the ASN.

### Fixed

- System Managers can import ASN Item Branch Cap with Data Import. Only Administrator could before. Stock Managers can too, once a site admin gives their role read, write and create on Data Import.
- An import refuses an ASN Item Branch Cap row whose Max Qty is 0, blank or not a number. On Frappe v15 a value such as `1,500` was read as 0, which removed the cap. To remove a cap, set Max Qty to 0 on the form.
- Uninstalling the app removes its custom fields and notifications. Left behind, they stopped a receipt or invoice that had an ASN from being saved.
- On ERPNext v15, a Subcontracting Receipt made from a Job ASN or Job Gate Pass holds only the ASN's order lines, not every open line of the order.
- Scanning a Job Gate Pass again opens its draft Subcontracting Receipt without setting the quantities back to the Gate Pass's. A shortage saved on the draft is kept.
- A Purchase Invoice made with the Create button links to its receipt's ASN and takes the supplier invoice number and date, as a scanned one does. An invoice that bills receipts of two ASNs is refused.
- A Subcontracting Receipt made from a Job Gate Pass takes the Gate Pass reference, invoice number and date, and challan number and date from the Gate Pass.
- On the desk, picking a Subcontracting Order on an ASN fills its open lines, so desk users can raise a Job ASN. The picker lists only the supplier's open Subcontracting Orders.
- On Frappe v15, a failed scan is logged in the Scan Log again. The background job that records it crashed.
- A Job ASN's remaining qty counts what other open ASNs declare, so two Job ASNs can no longer each declare the full remaining qty.
- Cancelling a Job ASN deletes its draft Subcontracting Receipts, as it already did for draft Purchase Receipts.
- Purchase Order lines are listed in their order on the Purchase Order when making an ASN on the desk and on the supplier portal.
- ASN bulk upload refuses a row whose rate, qty or invoice amount is not a number, whose invoice date cannot be read, whose vehicle number is blank or whose invoice number is too long. These rows were read as 0 or failed later in the background job.
- An ASN refuses a fractional qty on a whole-number UOM when it is saved, not when the receipt is made.
- The ASN list and form badge show the ASN's status (such as Received or Closed), not Submitted.
- Accounts Users can run the ASN Item Rate Difference report on Frappe v15.
- A Purchase Receipt made by scanning an ASN directly has Purchase Receipt Type Material, and one made from a Subcontracting Receipt scan has Job.
- Stock Managers can read Branch, so they can set up Stock Cap.
- The scan shortcut (Ctrl+Shift+S) works while a form field has focus.
- Two people scanning the same ASN at once both open the one draft receipt. The second scan showed an error before.
- On the supplier portal, the remove button of an ASN item row stays visible on laptop screens.
- Changing the supplier on a desk ASN asks once, and only when rows have items.

## [1.1.2] - 2026-12-03

### Fixed

- Desk scan scripts and supplier portal scripts now load as hashed Frappe bundles, so browsers pick up new code after each deploy without a hard refresh. Users must reload once after this release ships.

## [1.1.1] - 2026-11-30

### Fixed

- `pyproject.toml` declares the supported Frappe and ERPNext versions (v15 and v16) for bench.

## [1.1.0] - 2026-11-24

### Added

- Per-branch stock caps: a ceiling per item and branch in ASN Item Branch Cap, with Data Import and Version history.
- Saving an ASN warns on a stock cap breach. Submitting the ASN, bulk upload and Purchase Receipt submit are blocked. Suppliers see the message without the stock figures.
- Stock caps cover Job ASNs and Subcontracting Receipts, and compare lines in stock UOM.
- The supplier portal lists open Subcontracting Orders, so a supplier can raise a Job ASN against one.
- Scanning opens a Material or Job Gate Pass, then leads on to the Purchase Receipt or Subcontracting Receipt and the Purchase Invoice.
- Gate Pass Mode, a site switch read at scan time.
- A Subcontracting Receipt updates its Job ASN's received qty and status.
- Incomplete ASN drafts can be saved, and rate differences against the order are reported.
- Scan Code barcodes on the Purchase Receipt and Gate Pass print formats, drawn on demand by a scan image endpoint.
- Ctrl+Shift+S opens the scan dialog.
- The ASN's Connections tab lists its Gate Passes, Purchase Receipts, Subcontracting Receipts and Purchase Invoices.

### Changed

- Documents store their Scan Code instead of attached QR and barcode images.
- Putaway and the Quality Inspection scan chain are retired. A Purchase Receipt carries one Scan Code.
- `Item.custom_max_stock` is retired in favour of per-branch caps.
- A vehicle number is required before an ASN can be saved.
- Portal bulk ASN creation runs in the background.
- Scan dispatch is POST-only and rate-limited, and every whitelisted API declares its HTTP methods.
- Scan Logs are cleared after 180 days.
- The ASN Discrepancy and stale QC notifications are dropped.

### Removed

- The ASN Transition Log, the ASN Item Transition Trace report, and the Traceability section on the ASN form. The ASN's linked documents replace them (ADR 0005).

### Fixed

- Single-use scan codes are claimed atomically, and concurrent scans reopen one draft.
- A failed scan handler rolls back its partial writes.
- Scan dispatch and receipt creation check document permissions, and the Cypress seed endpoints are locked down.
- Server text in portal error lists and Scan Station alerts is escaped.
- Every ASN order line is checked against its order, supplier, item and UOM.
- An ASN closes when its linked receipt is submitted short. A second booking document is refused once the ASN is fully booked.
- A double submit no longer creates the same bulk ASNs twice.
- Gate Pass rows link to ASN lines, so a PO item shipped as several lines keeps each row's qty.
- A Subcontracting Receipt receives its Job ASN's invoice and transport references.
- `/asn/<name>` answers 404, not 500, when the caller may not view the ASN.
- The remaining raw SQL uses the query builder, and hot-path filter fields are indexed.

## [1.0.0] - 2026-10-09

### Added

- Supplier portal: create one ASN, or upload many, against open Purchase Orders. A submitted ASN opens at `/asn/<name>`.
- Desk: upload ASNs from a spreadsheet, with validation before anything is created. Vehicle details are copied onto the Purchase Receipt.
- Scan actions: QR and 16-character plain scan codes dispatch role-gated actions and write a Scan Log. Scanning a used code reopens the document it created.
- Scan handlers for Purchase Receipt, Quality Inspection, stock transfer, purchase return, and subcontracting dispatch and receipt.

[Unreleased]: https://github.com/Guru107/asn_module/compare/v1.5.0...HEAD
[1.5.0]: https://github.com/Guru107/asn_module/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/Guru107/asn_module/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/Guru107/asn_module/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/Guru107/asn_module/compare/v1.1.2...v1.2.0
[1.1.2]: https://github.com/Guru107/asn_module/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/Guru107/asn_module/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/Guru107/asn_module/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Guru107/asn_module/releases/tag/v1.0.0
