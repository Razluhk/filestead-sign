interface ContentHost {
  childElementCount: number
  contains(node: unknown): boolean
}

export function selectEmbeddedContentHost<T extends ContentHost>(
  contents: T[],
  shellContent: T | null,
  appRoot: unknown,
): T | null {
  const isNestedContent = (candidate: T) =>
    contents.some((content) => content !== candidate && content.contains(candidate))

  const emptyOverlay = contents.find(
    (content) =>
      content !== shellContent &&
      content.childElementCount === 0 &&
      !content.contains(appRoot) &&
      isNestedContent(content),
  )
  if (emptyOverlay) return emptyOverlay

  return (
    contents.find(
      (content) =>
        content !== shellContent && content.contains(appRoot) && isNestedContent(content),
    ) ?? null
  )
}

export function followEmbeddedContent(appRoot: HTMLElement): MutationObserver {
  const relocate = () => {
    const contents = Array.from(document.querySelectorAll<HTMLElement>('#content'))
    const shellContent = document.getElementById('app-content')?.closest<HTMLElement>('#content') ?? null
    const embeddedContent = selectEmbeddedContentHost(contents, shellContent, appRoot)

    if (embeddedContent && appRoot.parentElement !== embeddedContent) {
      embeddedContent.appendChild(appRoot)
    }
  }

  relocate()
  const observer = new MutationObserver(relocate)
  observer.observe(document.body, { childList: true, subtree: true })
  return observer
}
