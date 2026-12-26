import { useCallback, useEffect, useState } from 'react'

export type Route =
  | { name: 'articles' }
  | { name: 'generate'; articleId?: string }
  | { name: 'ops' }
  | { name: 'admin' }
  | { name: 'news' }
  | { name: 'newsArticle'; articleId: string }
  | { name: 'newsHistory' }
  | { name: 'newsStaff' }
  | { name: 'newsStaffArticle'; articleId: string }

function parse(hash: string): Route {
  const path = hash.replace(/^#\/?/, '').split('?')[0]
  const parts = path.split('/').filter(Boolean)
  if (parts[0] === 'generate') return { name: 'generate', articleId: parts[1] }
  if (parts[0] === 'ops') return { name: 'ops' }
  if (parts[0] === 'admin') return { name: 'admin' }
  if (parts[0] === 'news') {
    if (parts[1] === 'history') return { name: 'newsHistory' }
    if (parts[1] === 'staff') {
      return parts[2] ? { name: 'newsStaffArticle', articleId: parts[2] } : { name: 'newsStaff' }
    }
    if (parts[1]) return { name: 'newsArticle', articleId: parts[1] }
    return { name: 'news' }
  }
  return { name: 'articles' }
}

export function toHash(route: Route): string {
  if (route.name === 'generate') {
    return route.articleId ? `#/generate/${route.articleId}` : '#/generate'
  }
  if (route.name === 'newsArticle') return `#/news/${route.articleId}`
  if (route.name === 'newsHistory') return '#/news/history'
  if (route.name === 'newsStaff') return '#/news/staff'
  if (route.name === 'newsStaffArticle') return `#/news/staff/${route.articleId}`
  return `#/${route.name}`
}

export function scrollPageToTop() {
  const scroll = () => {
    window.scrollTo(0, 0)
    document.documentElement.scrollTop = 0
    document.body.scrollTop = 0
    document.documentElement.scrollLeft = 0
    document.body.scrollLeft = 0
  }
  scroll()
  requestAnimationFrame(scroll)
  window.setTimeout(scroll, 0)
  window.setTimeout(scroll, 50)
  window.setTimeout(scroll, 200)
}

export function useRoute(): [Route, (route: Route) => void] {
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash))

  useEffect(() => {
    const onChange = () => {
      setRoute(parse(window.location.hash))
      scrollPageToTop()
    }
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  const navigate = useCallback((next: Route) => {
    const hash = toHash(next)
    if (window.location.hash === hash) {
      setRoute(parse(hash))
      scrollPageToTop()
      return
    }
    window.location.hash = hash
  }, [])

  return [route, navigate]
}
