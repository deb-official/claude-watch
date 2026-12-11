// Claude Watch: draw a PDF page as a picture with the Mac's own PDFKit, for the phone's viewer.
//   osascript -l JavaScript pdfpage.js FILE info                      -> {"pages": n, "sizes": [[w, h], ...]}
//   osascript -l JavaScript pdfpage.js FILE PAGE WIDTH OUT png|jpg    -> writes the page (0-based) to OUT
ObjC.import('Foundation');
ObjC.import('AppKit');
ObjC.import('PDFKit');

function run(argv) {
  const [path, page, width, out, fmt] = argv;
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(path));
  if (!doc || doc.isNil()) return JSON.stringify({ error: 'cannot open' });
  const n = Number(doc.pageCount);
  if (page === 'info') {
    const sizes = [];
    for (let i = 0; i < n; i++) {
      const b = doc.pageAtIndex(i).boundsForBox($.kPDFDisplayBoxCropBox);
      sizes.push([Math.round(Number(b.size.width)), Math.round(Number(b.size.height))]);
    }
    return JSON.stringify({ pages: n, sizes: sizes });
  }
  const i = parseInt(page, 10);
  if (!(i >= 0 && i < n)) return JSON.stringify({ error: 'no such page' });
  const p = doc.pageAtIndex(i);
  const b = p.boundsForBox($.kPDFDisplayBoxCropBox);
  const w = parseInt(width, 10);
  const h = Math.max(1, Math.round(w * Number(b.size.height) / Number(b.size.width)));
  const img = p.thumbnailOfSizeForBox($.NSMakeSize(w, h), $.kPDFDisplayBoxCropBox);
  const rep = $.NSBitmapImageRep.imageRepWithData(img.TIFFRepresentation);
  const jpg = fmt === 'jpg';
  const props = jpg ? $.NSDictionary.dictionaryWithObjectForKey($.NSNumber.numberWithDouble(0.88), $.NSImageCompressionFactor) : $();
  const data = rep.representationUsingTypeProperties(jpg ? $.NSBitmapImageFileTypeJPEG : $.NSBitmapImageFileTypePNG, props);
  if (!data.writeToFileAtomically(out, true)) return JSON.stringify({ error: 'cannot write' });
  return JSON.stringify({ ok: true, w: w, h: h });
}
