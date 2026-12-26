/** Labels and helpers for the Phase 3 NEWS screens. */

type BadgeInfo = { label: string; cls: string }

export const RUN_STATUS: Record<string, BadgeInfo> = {
  QUEUED: { label: '待機中', cls: 'gray' },
  RESEARCHING: { label: '物件を調査中', cls: 'navyline' },
  WRITING: { label: '記事を作成中', cls: 'navyline' },
  COMPLETED: { label: '完了', cls: 'green' },
  PARTIAL: { label: '一部完了', cls: 'amber' },
  FAILED: { label: '失敗', cls: 'red' },
}

export const NEWS_STATUS: Record<string, BadgeInfo> = {
  GENERATING: { label: '作成中', cls: 'navyline' },
  DRAFT: { label: '下書き', cls: 'gray' },
  PUBLISHED: { label: '公開', cls: 'red' },
  FAILED: { label: '作成失敗', cls: 'outline-gray' },
}

export function isRunActive(status: string): boolean {
  return status === 'QUEUED' || status === 'RESEARCHING' || status === 'WRITING'
}

/** Fact keys in the order the editor shows them. */
export const FACT_LABELS: Array<[string, string]> = [
  ['name', '物件名'],
  ['address', '所在地'],
  ['municipality', '市区町村'],
  ['nearest_station', '最寄り駅'],
  ['access', 'アクセス'],
  ['building_type', '建物の種類'],
  ['structure', '構造'],
  ['floors', '地上階数'],
  ['basement_floors', '地下階数'],
  ['units', '総戸数'],
  ['site_area', '敷地面積'],
  ['total_floor_area', '延床面積'],
  ['developer', '事業主'],
  ['designer', '設計'],
  ['contractor', '施工'],
  ['construction_start', '着工'],
  ['completion', '竣工予定'],
  ['opening', '開業・入居予定'],
  ['progress', '工事の進捗'],
]

export function formatJaDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`
}

/** Google Maps at the building, for staff who go and take the photo. */
export function mapUrl(name: string, address: string): string {
  const place = address.replace(/[（(].*$/, '').split(/[、,]/)[0].trim() || name
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(place)}`
}

/** Paid stock photos (staff search and buy by hand). */
export function stockPhotoUrl(address: string): string {
  const city = address.replace(/^北海道/, '').match(/^(.+?)[市町村]/)?.[1] || '札幌'
  return `https://pixta.jp/tags/${encodeURIComponent(`${city} 建設中`)}`
}

/** Permission request for a photo on someone else's page (staff send it themselves). */
export function photoRequestText(property: string, pageUrl: string): string {
  return [
    'ご担当者様',
    '',
    '突然のご連絡失礼いたします。',
    '札幌市で電線・工具・建築資材の買取を行っておりますパワフルトレードセンターの【担当者名】と申します。',
    '',
    `弊社サイト（buyersbox.co.jp）のNEWSで「${property}」をご紹介する記事を準備しております。`,
    'つきましては、下記ページに掲載されているお写真を、記事内で使用させていただけないでしょうか。',
    '',
    `掲載ページ：${pageUrl}`,
    '使用箇所：弊社サイトのNEWS記事（1記事）',
    '表記：ご指定のクレジット表記と、貴サイトへのリンクを記載いたします。',
    '',
    '使用条件やご指定の表記がございましたら、お知らせいただけますと幸いです。',
    'ご許可をいただけない場合は使用いたしません。',
    'お忙しいところ恐れ入りますが、ご検討のほどよろしくお願いいたします。',
    '',
    'パワフルトレードセンター',
    '【担当者名】',
    '【メールアドレス・電話番号】',
  ].join('\n')
}
