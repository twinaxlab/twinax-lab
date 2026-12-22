// A question that comes after a wait (an import's end, the save points read before a Delete) must not take the place of
// a popup the user has opened since: it is said in a notice instead (import), or not asked at all (Delete).
// -> { dialog, notice }: the dialog to show, and what to say, if anything.
export function askLate(current, args, notice) {
  return current ? { dialog: current, notice } : { dialog: { kind: "confirm", args }, notice: null };
}

// One question at a time on its way: enter() is true for the first caller, false for the others until leave().
export function once() {
  let on = false;
  return { enter() { if (on) return false; on = true; return true; }, leave() { on = false; } };
}
