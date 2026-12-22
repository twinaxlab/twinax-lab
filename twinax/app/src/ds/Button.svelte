<script>
  // variant: default | primary | quiet | danger; size: m | s
  let { variant = "default", size = "m", type = "button", disabled = false, onclick, title, children, ...rest } = $props();
</script>
<button {type} {disabled} {onclick} {title} class="ds-btn {variant === 'default' ? '' : variant} {size === 's' ? 's' : ''}" {...rest}>{@render children?.()}</button>
