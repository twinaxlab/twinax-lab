<script>
  // The one mark of twinax lab: the arch of the owner's final logo, traced from public/brand/mark-dark-136.png (look/trace-mark.py),
  // one shape in one colour (currentColor), so it stays sharp at any size and takes the colour of its place (row 17).
  // Its width is the place's own --mark (default 34px), so no size is a number in a tag.
  let { label = "twinax lab" } = $props();
</script>

<svg class="mark" viewBox="6 6 133 110" role={label ? "img" : undefined} aria-label={label || undefined} aria-hidden={label ? undefined : "true"} fill="currentColor"><path d="M67.62 6.5c-20.12 1.88 -37.88 14.38 -46.75 32.62c-6 12.12 -7.62 21.25 -8.38 45.88c-0.25 6.62 -0.25 6.5 -0.5 7.25c-0.25 0.38 -0.75 1.25 -1.38 1.88c-10.75 12.25 5.88 29 17.5 17.5c4.12 -4.12 4.88 -9.12 2.25 -14.88c-0.88 -2 -0.88 -2.75 -0.5 -4.75c0.12 -0.62 0.38 -2.25 0.5 -3.62c1.38 -19 3.12 -27.5 6.75 -35.25c15.88 -33.25 61.75 -30 73.12 5.12c2 6 3.12 12.88 4.88 30c0 1.12 0.25 2.75 0.5 3.62c0.38 2.12 0.25 2.75 -0.5 4.38c-1.25 3 -1.5 3.88 -1.62 6c-0.5 11.12 13 17.25 21.12 9.62c5.38 -5 5.5 -12.5 0.38 -17.75c-2 -2 -2 -1.75 -2.12 -7c-0.5 -15.38 -0.75 -20.12 -1.75 -26.75c-3.88 -29.38 -25.88 -51.5 -53.38 -53.75c-2.38 -0.25 -8.25 -0.25 -10.12 -0.12Z"/></svg>

<style>
  .mark { display: block; flex: none; width: var(--mark, 34px); height: auto; }
</style>
