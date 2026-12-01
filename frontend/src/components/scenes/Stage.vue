<script setup lang="ts">
import type { VRM } from '@pixiv/three-vrm'
import type { AvatarModelMessage } from '@/services/protocol'
import type { SceneHost } from '@/composables/vrm/scene'

import { useElementSize } from '@vueuse/core'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

import type { AvatarDriver } from '@/composables/vrm/avatar-driver'

import type { BlendshapeMap } from '@/composables/vrm/face'

import { joinAssetUrl, lipLevelFromVisemes, P2lRenderer, createP2lRenderer } from '@/composables/p2l'
import { createAvatarDriver } from '@/composables/vrm/avatar-driver'
import { EyeSaccadeDriver } from '@/composables/vrm/eye-saccade'
import { FacialDriver } from '@/composables/vrm/face'
import { disposeVrm, loadVrm } from '@/composables/vrm/loader'
import { CAMERA_PRESETS, createSceneHost } from '@/composables/vrm/scene'
import LoadingScreen from '@/components/system/LoadingScreen.vue'
import { fetchFullState, fetchSkins } from '@/services/karada-rest'
import { useAudioStore } from '@/stores/audio'
import { useAvatarStore } from '@/stores/avatar'
import { useConnectionStore } from '@/stores/connection'
import { useSettingsStore } from '@/stores/settings'

declare global {
  interface Window {
    __stage?: Record<string, unknown> & { p2l?: P2lRenderer }
  }
}

const canvasRef = ref<HTMLCanvasElement | null>(null)
const p2lCanvasRef = ref<HTMLCanvasElement | null>(null)
const containerRef = ref<HTMLElement | null>(null)
const loadError = ref<string | null>(null)
const modelLoading = ref(false)
const rigLoading = ref(false)
/** 0–1 during VRM download, null while retargeting animations afterward
 * (that phase has no measurable byte size). */
const loadProgress = ref<number | null>(0)
const loadLabel = ref('summoning…')

const audio = useAudioStore()
const avatar = useAvatarStore()
const connection = useConnectionStore()
const settings = useSettingsStore()

const host = shallowRef<SceneHost | null>(null)
const currentVrm = shallowRef<VRM | null>(null)
const driver = shallowRef<AvatarDriver | null>(null)
const facial = shallowRef<FacialDriver | null>(null)
const eyes = shallowRef<EyeSaccadeDriver | null>(null)
const p2l = shallowRef<P2lRenderer | null>(null)

/**
 * Which renderer draws this Stage. `p2lrt` requires both the user flag and a
 * server-supplied `avatar_model` of that kind; anything else is the legacy VRM
 * path, which keeps its exact behaviour.
 */
const rendererKind = computed<'vrm' | 'p2lrt'>(() =>
  settings.avatarRenderer === 'p2lrt' && avatar.avatarModel?.kind === 'p2lrt' ? 'p2lrt' : 'vrm',
)

/**
 * Local rig fallback for the Stage-only build. The full integration sends
 * `avatar_model` from Karada; here the settings drawer supplies it so the
 * renderer switch works without DevTools. No clip map: the rig's modifier
 * motion clips are not idle animations and drive the hair and eyelashes
 * together, which looks wrong. Built-in blink, breathing and gaze stay on.
 */
const LOCAL_EXPRESSION_MAP: Record<string, string> = {
  idle: 'expr_idle',
  think: 'expr_think',
  touch: 'expr_touch',
  write: 'expr_write',
  talk: 'expr_talk',
  skin_change: 'expr_skin_change',
}
watch(
  () => [settings.avatarRenderer, settings.p2lRigUrl] as const,
  ([kind, url]) => {
    if (kind !== 'p2lrt' || !url)
      return
    avatar.handleMessage({
      type: 'avatar_model',
      kind: 'p2lrt',
      name: '2b',
      url,
      clip_map: {},
      expression_map: { ...LOCAL_EXPRESSION_MAP },
    })
  },
  { immediate: true },
)

let loadSequence = 0
let rigSequence = 0
let loadedRigUrl: string | null = null
let p2lIdleTime = 0

async function loadBlendshapeMap(modelUrl: string): Promise<BlendshapeMap> {
  try {
    const skinName = /\/skins\/([^/]+)\//.exec(modelUrl)?.[1]?.toLowerCase()
    const skins = await fetchSkins()
    const skin = skins.find(s => s.name.toLowerCase() === skinName) ?? skins[0]
    const persona = skin?.persona as { blendshape_map?: BlendshapeMap } | undefined
    return persona?.blendshape_map ?? {}
  }
  catch {
    return {}
  }
}

const { width, height } = useElementSize(containerRef)

async function switchModel(url: string): Promise<void> {
  const sceneHost = host.value
  if (!sceneHost)
    return
  const seq = ++loadSequence
  modelLoading.value = true
  loadError.value = null
  loadProgress.value = 0
  loadLabel.value = 'downloading model…'
  try {
    const vrm = await loadVrm(url, (fraction) => {
      if (seq === loadSequence)
        loadProgress.value = fraction
    })
    if (seq !== loadSequence) {
      // A newer model swap superseded this load.
      disposeVrm(vrm)
      return
    }
    loadProgress.value = null
    loadLabel.value = 'preparing animations…'
    if (currentVrm.value) {
      driver.value?.dispose()
      driver.value = null
      facial.value?.dispose()
      facial.value = null
      eyes.value = null
      sceneHost.avatarRoot.remove(currentVrm.value.scene)
      disposeVrm(currentVrm.value)
    }
    sceneHost.avatarRoot.add(vrm.scene)
    currentVrm.value = vrm

    const newFacial = new FacialDriver(vrm, await loadBlendshapeMap(url))
    newFacial.setFaceValues(avatar.faceValues)
    newFacial.setOverlay(avatar.expressionTargets)

    // The driver preloads idle + replays the server's current animation, so
    // the model is added already animating (no visible T-pose).
    const newDriver = await createAvatarDriver(vrm, {
      modelUrl: url,
      onDescriptorState: state => newFacial.setDescriptorState(state),
    })
    if (seq !== loadSequence) {
      newDriver.dispose()
      newFacial.dispose()
      return
    }
    facial.value = newFacial
    driver.value = newDriver
    eyes.value = new EyeSaccadeDriver(vrm)
  }
  catch (err) {
    if (seq === loadSequence)
      loadError.value = err instanceof Error ? err.message : String(err)
  }
  finally {
    if (seq === loadSequence)
      modelLoading.value = false
  }
}

// ── p2lrt rig lifecycle ──────────────────────────────────────────────────────

function disposeRig(): void {
  rigSequence++
  p2l.value?.dispose()
  p2l.value = null
  loadedRigUrl = null
  rigLoading.value = false
  if (window.__stage)
    delete window.__stage.p2l
}

async function ensureRig(model: AvatarModelMessage): Promise<void> {
  const canvas = p2lCanvasRef.value
  if (!canvas)
    return
  if (p2l.value && loadedRigUrl === model.url) {
    p2l.value.updateMaps(model.clip_map, model.expression_map)
    return
  }
  const seq = ++rigSequence
  rigLoading.value = true
  loadError.value = null
  loadLabel.value = 'loading rig…'
  try {
    const renderer = await createP2lRenderer(canvas, {
      playerUrl: joinAssetUrl(import.meta.env.BASE_URL, 'p2l/p2l.js'),
      wasmUrl: joinAssetUrl(import.meta.env.BASE_URL, 'p2l/p2l_runtime.wasm'),
      rigUrl: model.url,
      clipMap: model.clip_map,
      expressionMap: model.expression_map,
    })
    if (seq !== rigSequence) {
      // A newer rig swap superseded this load.
      renderer.dispose()
      return
    }
    p2l.value?.dispose()
    p2l.value = renderer
    loadedRigUrl = model.url
    renderer.playState(avatar.avatarClip?.state ?? 'idle')
    renderer.setExpressions(avatar.avatarExpressions)
    if (window.__stage)
      window.__stage.p2l = renderer
  }
  catch (err) {
    if (seq === rigSequence)
      loadError.value = err instanceof Error ? err.message : String(err)
  }
  finally {
    if (seq === rigSequence)
      rigLoading.value = false
  }
}

/** Keep the active renderer in sync with the flag + the server's model. */
function syncRenderer(): void {
  if (rendererKind.value === 'p2lrt' && avatar.avatarModel)
    void ensureRig(avatar.avatarModel)
  else
    disposeRig()
}

onMounted(async () => {
  const canvas = canvasRef.value
  if (!canvas)
    return

  const sceneHost = createSceneHost(canvas)
  host.value = sceneHost
  sceneHost.applyCameraPreset(CAMERA_PRESETS[settings.cameraPreset])

  sceneHost.onFrame((delta) => {
    driver.value?.update(delta)
    facial.value?.setVisemes(audio.sampleVisemes())
    facial.value?.update(delta)
    eyes.value?.update(delta)
    currentVrm.value?.update(delta)
    // The p2l player self-drives its own frame loop; the host only feeds it
    // the neutral lip-sync scalar from the audio analyser.
    p2l.value?.setLipSync(lipLevelFromVisemes(audio.sampleVisemes()))
    // The export has body deformers but no idle clip drives them, so without
    // this the skirt, legs and hands stay frozen. Small angles keep it calm.
    if (p2l.value && rendererKind.value === 'p2lrt') {
      p2lIdleTime += delta
      p2l.value.setParameter('ParamBodyAngleX', Math.sin(p2lIdleTime * 0.8) * 2)
      p2l.value.setParameter('ParamBodyAngleY', Math.sin(p2lIdleTime * 0.55) * 1.5)
      p2l.value.setParameter('ParamBreath', (Math.sin(p2lIdleTime * 1.1) + 1) * 0.2)
    }
  })

  connection.connect()

  // Initial avatar state comes from REST (works even before the WS handshake
  // finishes and regardless of which socket variant we ride).
  try {
    const state = await fetchFullState()
    if (!avatar.model && state.vrm_model?.url) {
      avatar.model = {
        name: state.vrm_model.name ?? '',
        url: state.vrm_model.url,
      }
    }
    if (state.face_values)
      avatar.faceValues = state.face_values

    // Renderer-neutral late join: the state endpoint reports the active rig and
    // its clip alongside the VRM fields. Seed it only if the socket hasn't
    // already delivered a fresher model.
    const rig = state.avatar?.avatar_model
    if (!avatar.avatarModel && rig?.kind === 'p2lrt' && rig.url) {
      const model: AvatarModelMessage = {
        type: 'avatar_model',
        kind: rig.kind,
        name: rig.name ?? '',
        url: rig.url,
        clip_map: rig.clip_map ?? {},
        expression_map: rig.expression_map ?? {},
        ...(rig.hash ? { hash: rig.hash } : {}),
        restore: true,
      }
      avatar.handleMessage(model)
      const clip = state.avatar?.avatar_clip
      if (clip) {
        avatar.handleMessage({
          type: 'avatar_clip',
          state: clip.state,
          clip_id: clip.clip_id,
          started_at: clip.started_at,
          layer: clip.layer,
          restore: true,
        })
      }
      for (const expression of state.avatar?.avatar_expressions ?? [])
        avatar.handleMessage({ type: 'avatar_expression', id: expression.id, intensity: expression.intensity, restore: true })
    }

    syncRenderer()

    // Late join mid-utterance: replay the current TTS clip seeked to where
    // the server says it is (may be blocked by autoplay policy until the
    // first user gesture — that's fine, the next utterance will play).
    const currentAudio = state.audio as { url?: string, offset_s?: number } | null
    if (currentAudio?.url) {
      audio.scheduleTts(
        { type: 'tts-play', ...currentAudio, url: currentAudio.url },
        currentAudio.offset_s ?? 0,
      )
    }
  }
  catch (err) {
    loadError.value = `Backend unreachable: ${err instanceof Error ? err.message : String(err)}`
    syncRenderer()
  }
})

watch(() => avatar.model?.url, (url) => {
  // The legacy VRM path only runs when it is the selected renderer.
  if (url && rendererKind.value === 'vrm')
    void switchModel(url)
})

watch([() => avatar.avatarModel, () => settings.avatarRenderer], () => {
  syncRenderer()
})

watch(rendererKind, (kind) => {
  if (kind === 'vrm' && avatar.model?.url && !currentVrm.value)
    void switchModel(avatar.model.url)
})

watch(() => avatar.avatarClip, (event) => {
  if (event)
    p2l.value?.applyClipEvent(event)
})

watch(() => avatar.avatarExpressions, (expressions) => {
  p2l.value?.setExpressions(expressions)
})

watch(() => avatar.animationEvent, (event) => {
  if (event && driver.value)
    void driver.value.applyAnimationEvent(event)
})

watch(() => avatar.preloadEvent, (event) => {
  if (event && driver.value)
    driver.value.applyPreloadEvent(event)
})

watch(() => avatar.faceValues, (values) => {
  facial.value?.setFaceValues(values)
})

watch(() => avatar.expressionTargets, (targets) => {
  facial.value?.setOverlay(targets)
})

watch(() => settings.cameraPreset, (preset) => {
  host.value?.applyCameraPreset(CAMERA_PRESETS[preset])
})

watch([width, height], ([w, h]) => {
  if (w && h)
    host.value?.setSize(w, h)
})

onBeforeUnmount(() => {
  loadSequence++
  disposeRig()
  driver.value?.dispose()
  driver.value = null
  facial.value?.dispose()
  facial.value = null
  eyes.value = null
  if (currentVrm.value) {
    host.value?.avatarRoot.remove(currentVrm.value.scene)
    disposeVrm(currentVrm.value)
    currentVrm.value = null
  }
  host.value?.dispose()
  host.value = null
  connection.disconnect()
})
</script>

<template>
  <div ref="containerRef" class="relative h-full w-full">
    <canvas ref="canvasRef" v-show="rendererKind !== 'p2lrt'" class="block h-full w-full" />
    <canvas ref="p2lCanvasRef" v-show="rendererKind === 'p2lrt'" class="absolute inset-0 block h-full w-full" />
    <LoadingScreen v-if="modelLoading || rigLoading" :progress="loadProgress" :label="loadLabel" />
    <div
      v-if="loadError"
      class="absolute bottom-4 left-1/2 max-w-lg -translate-x-1/2 rounded-lg bg-red-900/80 px-4 py-2 text-sm text-red-100"
    >
      {{ loadError }}
    </div>
  </div>
</template>

<style scoped>
.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.3s ease;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
