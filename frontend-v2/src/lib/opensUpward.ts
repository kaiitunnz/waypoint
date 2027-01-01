// Whether a menu of `height` px at `trigger` opens upwards: it does not fit below it in what is in
// view, and there is more room above.
export function opensUpward(trigger: Element, height: number): boolean {
  const rect = trigger.getBoundingClientRect();
  const below = (window.visualViewport?.height ?? window.innerHeight) - rect.bottom;
  return below < height && rect.top > below;
}
