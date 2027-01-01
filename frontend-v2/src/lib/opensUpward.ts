// Whether a menu of `height` px at `trigger` has more room above it than below, in what is in view.
export function opensUpward(trigger: Element, height: number): boolean {
  const rect = trigger.getBoundingClientRect();
  const below = (window.visualViewport?.height ?? window.innerHeight) - rect.bottom;
  return below < height && rect.top > below;
}
