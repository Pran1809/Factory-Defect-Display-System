// Phone photos are 3-8 MB (4000 x 3000 or more). The TV, the lists and phones never show more than about
// 2000 pixels, so such a photo is made smaller in the browser before it is uploaded: the same picture, sharp on a
// 4K screen, usually 300-900 KB. Every later view (TV, user page, admin) then loads several times faster.
//
// Anything unusual (an old browser, a broken file, a result that is not smaller) uploads the original unchanged.

const LONG_EDGE = 2560          // pixels: more than any TV or phone screen shows
const SMALL_ENOUGH = 1.2 * 1048576  // a photo already this small and not too large is left exactly as it is
const QUALITY = 0.86

async function decode(file) {
  if (typeof createImageBitmap === 'function') {
    try {
      // from-image: a phone photo taken sideways stays the right way up
      return await createImageBitmap(file, { imageOrientation: 'from-image' })
    } catch { /* older browser: fall back to an <img> */ }
  }
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    img.decoding = 'async'
    img.src = url
    await img.decode()
    return img
  } finally {
    URL.revokeObjectURL(url)
  }
}

function toBlob(canvas, type, quality) {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality))
}

/** The file to upload: a smaller copy of a large photo, or the original. Never throws. */
export async function shrinkImage(file) {
  try {
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) return file
    const pic = await decode(file)
    const w = pic.width, h = pic.height
    const scale = Math.min(1, LONG_EDGE / Math.max(w, h))
    if (scale === 1 && file.size <= SMALL_ENOUGH) { pic.close?.(); return file }
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(w * scale)
    canvas.height = Math.round(h * scale)
    const ctx = canvas.getContext('2d')
    ctx.imageSmoothingQuality = 'high'
    if (file.type !== 'image/jpeg') { ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, canvas.width, canvas.height) }
    ctx.drawImage(pic, 0, 0, canvas.width, canvas.height)
    pic.close?.()
    // A PNG (a drawing or a screenshot) stays a PNG when that is small enough: sharp lines, no blur.
    let blob = file.type === 'image/png' ? await toBlob(canvas, 'image/png') : null
    let type = 'image/png'
    if (!blob || blob.size > SMALL_ENOUGH) { blob = await toBlob(canvas, 'image/jpeg', QUALITY); type = 'image/jpeg' }
    canvas.width = canvas.height = 0  // frees the memory at once (phones)
    if (!blob || blob.size >= file.size) return file
    const base = file.name.replace(/\.[^.]+$/, '') || 'photo'
    return new File([blob], `${base}.${type === 'image/png' ? 'png' : 'jpg'}`, { type, lastModified: file.lastModified })
  } catch {
    return file
  }
}
