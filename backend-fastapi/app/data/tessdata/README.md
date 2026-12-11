Tesseract models used for medical-report OCR: `eng` and `hin`, `4.0.0_best_int`, copied byte for byte from the old
backend's `node_modules/@tesseract.js-data/{eng,hin}/4.0.0_best_int/` (packages @tesseract.js-data/eng@1.0.0 and
@tesseract.js-data/hin). They are decompressed into a private temp directory at first use, as the old service does.
