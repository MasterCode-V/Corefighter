/** Helpers for the staff-blog screens (NEWS articles written from staff photos). */

import type { NewsPhoto, StaffBlogWarning } from '../api'

/** What the server can read. A phone's HEIC is not in the list. */
export const PHOTO_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif']
export const PHOTO_ACCEPT = PHOTO_TYPES.join(',')

/** Used until the server's own limits have been loaded. */
export const DEFAULT_LIMITS = { maxPhotos: 6, maxPhotoMb: 15 }

export type PhotoLimits = { maxPhotos: number; maxPhotoMb: number }

function sameFile(a: File, b: File): boolean {
  return a.name === b.name && a.size === b.size && a.lastModified === b.lastModified
}

/**
 * Of the files staff picked, the ones that can be added now, and why the
 * others cannot. ``taken``: how many places are used already. ``current``:
 * files picked before, so the same file is not added twice.
 */
export function checkPhotoFiles(
  picked: File[],
  taken: number,
  limits: PhotoLimits,
  current: File[] = [],
): { accepted: File[]; problems: string[] } {
  const accepted: File[] = []
  const problems: string[] = []
  let overLimit = false
  for (const file of picked) {
    if ([...current, ...accepted].some((f) => sameFile(f, file))) continue
    if (!PHOTO_TYPES.includes(file.type)) {
      problems.push(`「${file.name}」は対応していない形式です（JPEG / PNG / WebP / GIF）。`)
      continue
    }
    if (file.size > limits.maxPhotoMb * 1024 * 1024) {
      problems.push(`「${file.name}」は${limits.maxPhotoMb}MBを超えています。`)
      continue
    }
    if (taken + accepted.length >= limits.maxPhotos) {
      overLimit = true
      continue
    }
    accepted.push(file)
  }
  if (overLimit) problems.push(`写真は${limits.maxPhotos}枚までです。`)
  return { accepted, problems }
}

/**
 * HTML as the browser writes it back (``<br />`` becomes ``<br>`` and so on),
 * so the editor's content can be compared with what is saved. A template's
 * content is inert: its images are not loaded.
 */
export function normalizeHtml(html: string): string {
  const box = document.createElement('template')
  box.innerHTML = html || ''
  return box.innerHTML
}

function pathOf(src: string): string {
  try {
    return decodeURIComponent(new URL(src, window.location.href).pathname)
  } catch {
    return ''
  }
}

/** The draft photo an image shows: by its id, or by its address (same rule as the server). */
function photoOf(img: Element, photos: NewsPhoto[]): NewsPhoto | undefined {
  const marker = img.getAttribute('data-photo') || ''
  const byId = marker ? photos.find((p) => p.id === marker) : undefined
  if (byId) return byId
  const path = pathOf(img.getAttribute('src') || '')
  return path ? photos.find((p) => p.url && path.endsWith(pathOf(p.url))) : undefined
}

function parseBody(html: string): HTMLTemplateElement {
  const box = document.createElement('template')
  box.innerHTML = html || ''
  return box
}

function imagesOf(block: Element): Element[] {
  return block.matches('img') ? [block] : Array.from(block.querySelectorAll('img'))
}

/**
 * Where each photo sits in the body: the number of its block (paragraph)
 * counted from the top. A photo that is not in the body has no entry.
 */
export function photoPlaces(
  html: string,
  photos: NewsPhoto[],
): { places: Map<string, number>; blocks: number } {
  const blocks = Array.from(parseBody(html).content.children)
  const places = new Map<string, number>()
  blocks.forEach((block, index) => {
    for (const img of imagesOf(block)) {
      const photo = photoOf(img, photos)
      if (photo && !places.has(photo.id)) places.set(photo.id, index + 1)
    }
  })
  return { places, blocks: blocks.length }
}

/** True when the body shows nothing: no text and no picture (an emptied editor leaves a ``<br>``). */
export function bodyIsEmpty(html: string): boolean {
  const content = parseBody(html).content
  return !content.textContent?.trim() && !content.querySelector('img')
}

/** The body with this photo added as its last block. */
export function addPhotoToBody(html: string, photo: NewsPhoto): string {
  return normalizeHtml(`${(html || '').trimEnd()}\n${photo.html}`)
}

/** The body without this photo (the paragraph that only held it goes too). */
export function removePhotoFromBody(html: string, photo: NewsPhoto): string {
  const box = parseBody(html)
  box.content.querySelectorAll('img').forEach((img) => {
    if (!photoOf(img, [photo])) return
    const parent = img.parentElement
    img.remove()
    if (parent?.matches('p, div') && !parent.textContent?.trim() && !parent.querySelector('img')) {
      parent.remove()
    }
  })
  return box.innerHTML
}

/** The body with this photo's block moved one block up (-1) or down (1). */
export function movePhotoInBody(html: string, photo: NewsPhoto, direction: -1 | 1): string {
  const box = parseBody(html)
  const block = Array.from(box.content.children).find((el) =>
    imagesOf(el).some((img) => photoOf(img, [photo])),
  )
  const other = block && (direction < 0 ? block.previousElementSibling : block.nextElementSibling)
  if (!block || !other) return html
  if (direction < 0) other.before(block)
  else other.after(block)
  return box.innerHTML
}

/** For comparing wording, as the server does: full-width forms folded, no whitespace. */
function squash(text: string): string {
  return (text || '').normalize('NFKC').replace(/\s+/g, '')
}

/** The findings whose wording is still in the title, the body or the excerpt. */
export function openWarnings(
  warnings: StaffBlogWarning[] | undefined,
  title: string,
  bodyHtml: string,
  excerpt = '',
): StaffBlogWarning[] {
  const text = squash(`${title}\n${parseBody(bodyHtml).content.textContent || ''}\n${excerpt}`)
  return (warnings || []).filter((w) => {
    const phrase = squash(w.phrase).replace(/\*/g, '')
    return phrase.length > 0 && text.includes(phrase)
  })
}

/**
 * Keeps the editor's content to what the post can show.
 *
 * - A picture that is not one of the draft's photos (pasted in) would be left
 *   out of the post, so it is taken out at once instead of vanishing later.
 * - A photo sits in a centred paragraph. A new line made right after it
 *   inherits the centring; text paragraphs go back to normal.
 */
export function tidyStaffBody(root: HTMLElement, photos: NewsPhoto[]): void {
  root.querySelectorAll('img').forEach((img) => {
    if (!photoOf(img, photos)) img.remove()
  })
  root.querySelectorAll<HTMLElement>('p, div').forEach((block) => {
    if (!block.style.textAlign || block.querySelector('img')) return
    block.style.textAlign = ''
    if (!block.getAttribute('style')?.trim()) block.removeAttribute('style')
  })
}
