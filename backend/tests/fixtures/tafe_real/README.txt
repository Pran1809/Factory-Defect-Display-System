Sanitised copies of two REAL TAFE Channel pages (15/12/2026), used to test the details readers:
  tips1_details_popup_empty.html  - TIPS I "View Details" popup as TAFE returned it to the app (record not loaded)
  tips2_report_empty.html         - TIPS II 8D report page as TAFE returned it to the app (record not loaded)
Removed: all scripts, styles, comments, every value/href/action attribute (tokens, session ids, keys), the vendor
name and the page date. Kept: element ids and layout, so the tests check the readers against the real structure.
The tests fill synthetic values into the real field ids; no real record data is stored here.
