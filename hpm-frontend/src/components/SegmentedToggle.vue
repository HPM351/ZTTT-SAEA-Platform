<template>
  <div
    ref="railRef"
    class="seg-toggle"
    :class="[
      `seg-toggle--${size}`,
      { 'is-block': block, 'is-disabled': disabled },
    ]"
    role="radiogroup"
    :aria-label="ariaLabel || undefined"
    :aria-disabled="disabled ? 'true' : undefined"
  >
    <span
      class="seg-toggle__slider"
      :class="{ 'is-ready': sliderReady, 'is-hidden': !sliderVisible }"
      :style="sliderStyle"
      aria-hidden="true"
    ></span>
    <button
      v-for="(opt, idx) in options"
      :key="String(opt.value)"
      :ref="(el) => setOptionRef(el, idx)"
      type="button"
      class="seg-toggle__btn"
      :class="{
        'is-active': isSelected(opt.value),
        'is-fallback-active': isSelected(opt.value) && !sliderVisible,
      }"
      role="radio"
      :aria-checked="isSelected(opt.value) ? 'true' : 'false'"
      :tabindex="isSelected(opt.value) ? 0 : -1"
      :disabled="disabled || Boolean(opt.disabled)"
      @click="selectOption(opt)"
      @keydown="onKeydown($event, idx)"
    >
      <span class="seg-toggle__label">{{ opt.label }}</span>
    </button>
  </div>
</template>

<script setup>
import {
  ref,
  computed,
  watch,
  nextTick,
  onMounted,
  onBeforeUnmount,
  onBeforeUpdate,
} from "vue";

const props = defineProps({
  modelValue: {
    type: [String, Number, Boolean],
    required: true,
  },
  options: {
    type: Array,
    required: true,
  },
  size: {
    type: String,
    default: "medium",
    validator: (val) => ["small", "medium"].includes(val),
  },
  block: {
    type: Boolean,
    default: false,
  },
  disabled: {
    type: Boolean,
    default: false,
  },
  ariaLabel: {
    type: String,
    default: "",
  },
});

const emit = defineEmits(["update:modelValue", "change"]);

const railRef = ref(null);
const optionRefs = ref([]);
const sliderLeft = ref(0);
const sliderWidth = ref(0);
const sliderVisible = ref(false);
const sliderReady = ref(false);
let resizeObserver = null;
let readyRaf = null;

onBeforeUpdate(() => {
  optionRefs.value = [];
});

const setOptionRef = (el, idx) => {
  if (el) optionRefs.value[idx] = el;
};

const isSelected = (value) => props.modelValue === value;

const activeIndex = computed(() =>
  props.options.findIndex((opt) => opt.value === props.modelValue)
);

const sliderStyle = computed(() => ({
  transform: `translate3d(${sliderLeft.value}px, 0, 0)`,
  width: `${sliderWidth.value}px`,
}));

const updateSlider = (animate = true) => {
  const idx = activeIndex.value;
  const activeEl = idx >= 0 ? optionRefs.value[idx] : null;
  if (!activeEl || activeEl.offsetWidth === 0) {
    sliderVisible.value = false;
    return;
  }

  if (!animate) {
    sliderReady.value = false;
  }

  sliderLeft.value = activeEl.offsetLeft;
  sliderWidth.value = activeEl.offsetWidth;
  sliderVisible.value = true;

  if (!animate) {
    if (readyRaf) cancelAnimationFrame(readyRaf);
    readyRaf = requestAnimationFrame(() => {
      sliderReady.value = true;
      readyRaf = null;
    });
  }
};

const selectOption = (opt) => {
  if (props.disabled || opt.disabled) return;
  if (props.modelValue === opt.value) return;
  emit("update:modelValue", opt.value);
  emit("change", opt.value);
};

const onKeydown = (event, currentIdx) => {
  if (props.disabled) return;
  const total = props.options.length;
  if (total <= 1) return;

  let nextIdx = null;
  if (event.key === "ArrowRight" || event.key === "ArrowDown") {
    nextIdx = (currentIdx + 1) % total;
  } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
    nextIdx = (currentIdx - 1 + total) % total;
  } else if (event.key === "Home") {
    nextIdx = 0;
  } else if (event.key === "End") {
    nextIdx = total - 1;
  }

  if (nextIdx === null) return;
  event.preventDefault();

  for (let step = 0; step < total; step++) {
    const candidateIdx = (nextIdx + step) % total;
    const candidate = props.options[candidateIdx];
    if (candidate && !candidate.disabled) {
      selectOption(candidate);
      nextTick(() => {
        optionRefs.value[candidateIdx]?.focus();
      });
      break;
    }
  }
};

watch(
  () => [props.modelValue, props.options],
  () => {
    nextTick(() => updateSlider(sliderVisible.value));
  },
  { deep: true }
);

onMounted(() => {
  nextTick(() => {
    updateSlider(false);
    if (typeof ResizeObserver !== "undefined" && railRef.value) {
      resizeObserver = new ResizeObserver(() => {
        updateSlider(false);
      });
      resizeObserver.observe(railRef.value);
    }
  });
});

onBeforeUnmount(() => {
  if (resizeObserver) {
    resizeObserver.disconnect();
    resizeObserver = null;
  }
  if (readyRaf) {
    cancelAnimationFrame(readyRaf);
    readyRaf = null;
  }
});
</script>

<style scoped>
.seg-toggle {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  max-width: 100%;
  overflow-x: auto;
  scrollbar-width: none;
  border-radius: var(--radius-control);
  background: var(--seg-rail-bg);
  box-shadow: var(--seg-rail-shadow);
  user-select: none;
  flex-shrink: 0;
  vertical-align: middle;
}

.seg-toggle::-webkit-scrollbar {
  display: none;
}

.seg-toggle.is-block {
  display: flex;
  width: 100%;
}

.seg-toggle.is-block .seg-toggle__btn {
  flex: 1 1 0;
}

.seg-toggle.is-disabled {
  opacity: 0.52;
  pointer-events: none;
}

/* 滑块和选中文字走分段开关的令牌：浅色是浮在凹槽轨道上的镜片滑块配深色字（和顶栏导航胶囊一样），
   深色是原来的反色胶囊配浅色字 */
.seg-toggle__slider {
  position: absolute;
  top: 3px;
  bottom: 3px;
  left: 0;
  border-radius: 7px;
  background: var(--seg-pill-bg);
  box-shadow: var(--seg-pill-shadow);
  pointer-events: none;
  z-index: 0;
  will-change: transform, width;
}

/* 镜片的切面描边：画在滑块自己的伪元素上；深色下 --seg-pill-edge 是 none */
@supports ((mask-composite: exclude) or (-webkit-mask-composite: xor)) {
  .seg-toggle__slider::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: inherit;
    padding: 1.5px;
    background: var(--seg-pill-edge);
    -webkit-mask:
      linear-gradient(#000 0 0) content-box,
      linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask:
      linear-gradient(#000 0 0) content-box,
      linear-gradient(#000 0 0);
    mask-composite: exclude;
  }
}

.seg-toggle__slider.is-ready {
  transition:
    transform 260ms cubic-bezier(0.4, 0, 0.2, 1),
    width 260ms cubic-bezier(0.4, 0, 0.2, 1),
    opacity 150ms var(--ease-out);
}

.seg-toggle__slider.is-hidden {
  opacity: 0;
}

.seg-toggle__btn {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 13px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition:
    color 160ms var(--ease-out),
    background-color 140ms var(--ease-out),
    transform 140ms var(--ease-out);
}

.seg-toggle--small .seg-toggle__btn {
  height: 24px;
  padding: 0 10px;
  font-size: 12.5px;
}

.seg-toggle__btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -1px;
}

@media (hover: hover) {
  .seg-toggle__btn:not(.is-active):not(:disabled):hover {
    color: var(--text-primary);
    background: var(--seg-hover-bg);
  }
}

.seg-toggle__btn:not(:disabled):active {
  transform: scale(0.96);
}

.seg-toggle__btn.is-active {
  color: var(--seg-pill-text);
  font-weight: 600;
}

/* 滑块还没量好位置时（刚挂载、容器宽度为 0），选中的那一项自己画成滑块的样子 */
.seg-toggle__btn.is-fallback-active {
  background: var(--seg-pill-bg);
  box-shadow: var(--seg-pill-shadow);
}

.seg-toggle__btn:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.seg-toggle__label {
  display: inline-flex;
  align-items: center;
}

@media (prefers-reduced-motion: reduce) {
  .seg-toggle__slider,
  .seg-toggle__btn {
    transition-duration: 0.01ms !important;
  }
}
</style>
