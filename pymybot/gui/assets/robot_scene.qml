import QtQuick
import QtQuick3D
import QtQuick3D.Helpers

// P2 quadruped: four legs standing on the floor + a pan/tilt servo gimbal.
// Exposed to Python: legAngles[4], gimbalYaw, gimbalPitch. The gimbal only
// follows the state feed: it never moves on its own.
View3D {
    id: view
    // Everything below is data the world sends: the legs it carries and where
    // they mount, their neutral angles, and the static scene props. The view
    // reads it instead of assuming a four-legged robot, so a world that
    // declares six legs or none renders without touching this file.
    property var sceneLegs: []
    property var sceneProps: []
    property var sceneParts: []
    property var robotTextures: ({})
    // Weather follows the simulation tick, never a second wall clock.
    property real rainRate: 0
    property real weatherTime: 0
    property real lightning: 0
    property var lightningPaths: []
    Canvas {
        id: rainLayer
        objectName: "rainLayer"
        anchors.fill: parent
        visible: view.rainRate > 0
        onVisibleChanged: if (visible) requestPaint()
        onWidthChanged: if (visible) requestPaint()
        onHeightChanged: if (visible) requestPaint()
        Connections {
            target: view
            function onWeatherTimeChanged() { if (rainLayer.visible) rainLayer.requestPaint() }
            function onRainRateChanged() { if (rainLayer.visible) rainLayer.requestPaint() }
        }
        onPaint: {
            const ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            const t = view.weatherTime
            const count = Math.min(3500, Math.max(1, Math.round(240 * Math.sqrt(view.rainRate / 50) * width * height / 307200)))
            ctx.strokeStyle = "rgba(61,111,156,0.43)"
            ctx.lineWidth = Math.max(1, height / 720)
            ctx.beginPath()
            for (let i = 1; i <= count; ++i) {
                const speed = 0.7 + (i * 0.754877666 % 1)
                const u = i * 0.618033989 - t * speed * 0.09
                const x = (u - Math.floor(u)) * width
                const y = (i * 0.414213562 + t * speed) % 1 * height
                const len = Math.max(2, height * speed * 0.025)
                ctx.moveTo(x, y)
                ctx.lineTo(x - len * 0.12, y + len)
            }
            ctx.stroke()
        }
    }
    DirectionalLight {
        objectName: "lightningLight"
        castsShadow: view.lightning > 0
        // A brief flash gains nothing from a high-resolution shadow map.
        shadowMapQuality: Light.ShadowMapQualityLow
        shadowMapFar: Math.max(6000, view.cameraDistance + view.floorSpan * 100)
        shadowFactor: 90
        eulerRotation.x: -60
        eulerRotation.y: -35
        color: "#d8e8ff"
        brightness: 3.2 * view.lightning
        ambientColor: Qt.rgba(0.12 * view.lightning, 0.15 * view.lightning, 0.2 * view.lightning, 1)
    }

    property var surfaceFactory: null
    // Non-glowing instance parts share one PrincipledMaterial per colour and
    // texture instead of creating a material per model (hundreds on a crowded
    // scene). Materials with an active aura or strike keep their own binding.
    property var sharedMaterials: ({})
    // Precompiled prototypes: Component.createObject skips the QML parse that
    // Qt.createQmlObject performs for every distinct shared material.
    Component {
        id: sharedMaterialPrototype
        PrincipledMaterial {
            objectName: "sharedPartMaterial"
            metalness: 0.1
            roughness: 0.85
        }
    }
    Component {
        id: partTexturePrototype
        Texture {
            objectName: "partTexture"
            tilingModeHorizontal: Texture.Repeat
            tilingModeVertical: Texture.Repeat
            generateMipmaps: true
            mipFilter: Texture.Linear
        }
    }
    function sharedPartMaterial(part, color) {
        const texture = part && part.texture ? String(part.texture) : ""
        const base = String(color || "#64748b")
        const key = base + "|" + texture
        let material = sharedMaterials[key]
        if (material !== undefined) return material
        material = sharedMaterialPrototype.createObject(view)
        if (texture) {
            const map = partTexturePrototype.createObject(material)
            map.source = texture
            material.baseColor = "#ffffff"
            material.baseColorMap = map
        } else {
            material.baseColor = base
        }
        sharedMaterials[key] = material
        return material
    }
    property real primaryScale: 1
    component SurfaceModel: Model {
        property var surface: materials.length ? materials[0].surface : null
        property string shape: "cube"
        property real meshScale: 1
        readonly property real instanceScale: (surface && surface.instanceScale ? surface.instanceScale : 1) * meshScale
        geometry: view.surfaceFactory && surface && surface.texture && scale.x && scale.y && scale.z
                  ? view.surfaceFactory.mesh(surface.texture, shape, scale.times(instanceScale), surface.tileWidth)
                  : null
        source: geometry ? "" : view.propSource(shape)
    }
    component PartMaterial: PrincipledMaterial {
        property var surface: null
        property string auraKey: view.primaryAuraId
        property var auraMap: view.auras
        property real strikeWeight: 0.0
        readonly property vector3d glowVector: view.auraGlow(auraKey, auraMap)
        readonly property real strikeLevel: view.strikeGlowLevel * strikeWeight
        readonly property string mapSource: surface ? surface.texture || "" : ""
        property color fallbackColor: "#ffffff"
        baseColor: mapSource ? "#ffffff" : fallbackColor
        baseColorMap: mapSource ? imageMap : null
        emissiveFactor: Qt.vector3d(glowVector.x + strikeLevel,
                                    glowVector.y + strikeLevel * 0.62,
                                    glowVector.z + strikeLevel * 0.22)
        Texture {
            id: imageMap
            objectName: mapSource ? "partTexture" : ""
            source: mapSource
            tilingModeHorizontal: Texture.Repeat
            tilingModeVertical: Texture.Repeat
            generateMipmaps: true
            mipFilter: Texture.Linear
        }
    }
    property var articulatedModels: []
    property bool articulatedPrimary: false
    property var articulatedTransforms: ({})
    property var instanceTransformStore: null
    property var monsterAttacks: ({})
    property var sceneInstances: []
    // GPU instance batches for live non-emissive instances (one draw call per
    // geometry+material) and the ids currently covered by them. Instances not
    // listed here fall back to the per-part nodes below (aura actors, or a dead
    // rig playing its fall/fold animation).
    property var instanceBatches: []
    property var instancedIds: ({})
    property var instancePoses: ({})
    property var auras: []
    property string primaryAuraId: ""
    property var nameplates: []
    property bool strikeActive: false
    property real strikeProgress: 0
    property string strikePhase: ""
    function strikeClamp01(value) {
        return Math.max(0, Math.min(1, Number(value || 0)))
    }
    function strikeSmooth(value) {
        var x = view.strikeClamp01(value)
        return x * x * (3 - 2 * x)
    }
    function strikeCharge() {
        if (!view.strikeActive) return 0
        var p = view.strikeClamp01(view.strikeProgress)
        return view.strikeSmooth(p / 0.20) * (1 - view.strikeSmooth((p - 0.28) / 0.12))
    }
    function strikeThrust() {
        if (!view.strikeActive) return 0
        var p = view.strikeClamp01(view.strikeProgress)
        return view.strikeSmooth((p - 0.20) / 0.16) * (1 - view.strikeSmooth((p - 0.60) / 0.20))
    }
    function strikeBurst() {
        if (!view.strikeActive) return 0
        var p = view.strikeClamp01(view.strikeProgress)
        return view.strikeSmooth((p - 0.42) / 0.045) * (1 - view.strikeSmooth((p - 0.47) / 0.23))
    }
    function strikeRingGrow() {
        var p = view.strikeClamp01(view.strikeProgress)
        return view.strikeClamp01((p - 0.42) / 0.34)
    }
    function strikeRingLevel() {
        if (!view.strikeActive) return 0
        var p = view.strikeClamp01(view.strikeProgress)
        return view.strikeSmooth((p - 0.42) / 0.035) * (1 - view.strikeSmooth((p - 0.50) / 0.26))
    }
    readonly property real strikeChargeLevel: view.strikeCharge()
    readonly property real strikeThrustLevel: view.strikeThrust()
    readonly property real strikeBurstLevel: view.strikeBurst()
    readonly property real strikeRingGrowth: view.strikeRingGrow()
    readonly property real strikeRingLife: view.strikeRingLevel()
    readonly property real strikeGlowLevel: view.strikeActive
        ? Math.min(2.8, view.strikeChargeLevel * 0.8
                     + view.strikeThrustLevel * 1.25
                     + view.strikeBurstLevel * 2.2)
        : 0
    readonly property var primaryActor: {
        for (var i = 0; i < view.nameplates.length; ++i) {
            if (view.nameplates[i] && view.nameplates[i].primary)
                return view.nameplates[i]
        }
        return null
    }
    readonly property bool primaryDead: view.primaryActor !== null
        && view.primaryActor.alive === false
    readonly property bool primaryDeadMonster: view.primaryDead
        && view.primaryActor.role === "monster"
    readonly property var deadMonsters: {
        var map = ({})
        for (var i = 0; i < view.nameplates.length; ++i) {
            var actor = view.nameplates[i]
            if (actor && actor.alive === false)
                map[actor.id] = true
        }
        return map
    }
    function nameplatePoint(actor) {
        // Touch the camera/scene properties so the projection binding updates
        // when the orbit, zoom, viewport or followed body moves.
        var refresh = view.cameraYawDeg + view.cameraPitchDeg + camera.z
                    + view.cameraFollowX + view.cameraFollowZ + view.width + view.height
        if (refresh === -1) return Qt.vector3d(0, 0, -1)
        return view.mapFrom3DScene(Qt.vector3d(actor.x * 1000,
                                               (actor.y + actor.height + 0.08) * 1000,
                                               actor.z * 1000))
    }
    function nameplateHpRatio(actor) {
        if (!actor || !isFinite(actor.maxHp) || actor.maxHp <= 0) return 0
        return Math.max(0, Math.min(1, Number(actor.hp || 0) / Number(actor.maxHp)))
    }
    function nameplateHpColor(actor) {
        var ratio = view.nameplateHpRatio(actor)
        if (ratio > 0.55) return "#22c55e"
        if (ratio > 0.25) return "#f59e0b"
        return "#ef4444"
    }
    function nameplateBorder(role) {
        if (role === "monster") return "#ef4444"
        if (role === "npc") return "#f59e0b"
        if (role === "human") return "#38bdf8"
        return "#94a3b8"
    }
    function auraClamp01(value) {
        return Math.max(0, Math.min(1, Number(value || 0)))
    }
    function auraSmoothstep(value) {
        var x = view.auraClamp01(value)
        return x * x * (3 - 2 * x)
    }
    function auraFade(progress) {
        var p = view.auraClamp01(progress)
        return view.auraClamp01(p / 0.05) * view.auraClamp01((1 - p) / 0.30)
    }
    function auraSource(progress) {
        var p = view.auraClamp01(progress)
        return view.auraFade(p) * view.auraSmoothstep((p - 0.18) / 0.12)
    }
    function auraEnvelope(progress) {
        var p = view.auraClamp01(progress)
        var source = view.auraSmoothstep((p - 0.18) / 0.12)
        // First the body is lit softly, then it becomes the actual light source.
        return view.auraFade(p) * (0.40 + 0.60 * source)
    }
    function auraRingLife(progress) {
        var p = view.auraClamp01(progress)
        return view.auraClamp01(p / 0.015) * view.auraClamp01((0.46 - p) / 0.28)
    }
    function auraRingGrow(progress) {
        var q = view.auraClamp01(Number(progress || 0) / 0.18)
        return 1 - (1 - q) * (1 - q)
    }
    function auraInfo(id, list) {
        if (!list) return null
        for (var i = 0; i < list.length; ++i) {
            var a = list[i]
            if (a && a.id === id) {
                return { id: a.id, color: a.color || "#ffd166",
                         r: a.r === undefined ? 1 : Number(a.r),
                         g: a.g === undefined ? 1 : Number(a.g),
                         b: a.b === undefined ? 1 : Number(a.b),
                         amount: view.auraEnvelope(a.progress),
                         intensity: a.intensity === undefined ? 1 : Number(a.intensity),
                         progress: Number(a.progress || 0),
                         radius: a.radius === undefined ? 0.8 : Number(a.radius),
                         x: Number(a.x || 0), y: Number(a.y || 0.2), z: Number(a.z || 0) }
            }
        }
        return null
    }
    function auraGlow(id, list) {
        var a = view.auraInfo(id, list)
        if (!a) return Qt.vector3d(0, 0, 0)
        var k = Math.min(4.0, Math.max(0, a.intensity)) * a.amount
        return Qt.vector3d(a.r * k, a.g * k, a.b * k)
    }
    function worldPoint(p) { return Qt.vector3d(1000*p[0], 1000*p[1], 1000*p[2]) }
    function worldRotation(q) { return Qt.quaternion(q[0], q[1], q[2], q[3]) }
    // The grid the floor is drawn with, in scene millimetres. A world that
    // describes a 14 cm planter needs a finer grid than one describing a
    // two-metre quadruped, so the spacing comes from the world.
    property real gridStep: 200
    property int gridLines: 21
    readonly property int gridHalf: Math.floor(gridLines / 2)
    property var sceneOrder: []
    // Values per leg, in sceneLegs order, refreshed by set_scene().
    property var legAngles: []
    property var legHip: []
    property var legThigh: []
    property var legThighMirror: []
    property var legClaw: []
    property var legX: []
    property var legYaw: []
    property var legZ: []

    // Index of a leg id inside sceneOrder, or -1. The world's own leg order is
    // not the scene's, so the view resolves by id instead of by position.
    function orderIndex(id) {
        for (var i = 0; i < sceneOrder.length; i++) {
            if (sceneOrder[i] === id) return i
        }
        return -1
    }
    function angleAt(list, slot, fallback) {
        for (var i = 0; i < sceneLegs.length; i++) {
            if (sceneLegs[i].id === slot) return list[i]
        }
        return fallback
    }
    function hipOf(slot) { return angleAt(legHip, slot, 90) }
    // How far a joint has turned from its neutral, straight from the angle the
    // servo reports. Servo.lua has already applied the calibration and the
    // backwards mount, so the reading is the physical angle: subtracting the
    // neutral gives the travel, and the joint is drawn at that travel. Undoing
    // the same mount here would cancel it back out and send the leg the wrong
    // way.
    function hipDelta(slot) {
        return view.hipOf(slot) - view.hipNeutralOf(slot)
    }
    function hipNeutralOf(slot) {
        for (var i = 0; i < sceneLegs.length; i++) {
            if (sceneLegs[i].id === slot) return sceneLegs[i].hipNeutral
        }
        return 90
    }
    function thighOf(slot) { return angleAt(legThigh, slot, 0) }
    function thighNeutralOf(slot) {
        for (var i = 0; i < sceneLegs.length; i++) {
            if (sceneLegs[i].id === slot) return sceneLegs[i].thighNeutral
        }
        return 0
    }
    // Same rule as the hip: the reading is already the physical angle, so the
    // travel is just the distance from neutral.
    function thighDelta(slot) {
        return view.thighOf(slot) - view.thighNeutralOf(slot)
    }
    function clawOf(slot) { return angleAt(legClaw, slot, 25) }
    // The world states positions and sizes in metres while the scene works in
    // millimetres, and a Cube or Cylinder is 100 units across. The numbers
    // arrive already split into scalars, so nothing here has to know how a
    // vector is wrapped.
    function propSource(primitive) {
        if (primitive === "cylinder") return "#Cylinder"
        if (primitive === "sphere") return "#Sphere"
        return "#Cube"
    }
    // A part states its position in metres and its size as a multiple of the
    // primitive, which is 100 units across on the scene's millimetre grid. So
    // the position scales by a thousand and the size not at all: 0.15 m above
    // the floor is y = 150, and a 1.6 body is 160 units wide.
    function propPosition(px, py, pz) {
        return Qt.vector3d(px * 1000, py * 1000, pz * 1000)
    }
    function propScale(sx, sy, sz) {
        return Qt.vector3d(sx, sy, sz)
    }
    function propColor(name) {
        var palette = {
            "amber": "#f59e0b", "black": "#0a0e14", "blue_600": "#2563eb",
            "cyan": "#22d3ee", "cyan_400": "#22d3ee", "green": "#4ade80",
            "red": "#f87171", "sky": "#38bdf8", "slate": "#475569",
            "slate_400": "#94a3b8", "slate_500": "#64748b", "slate_700": "#334155",
            "slate_800": "#1e293b", "slate_950": "#0a0e14", "white": "#f8fafc"
        }
        return palette[name] !== undefined ? palette[name] : "#64748b"
    }
    property real gimbalYaw: 0
    property real gimbalPitch: -5
    // Body, sensor pod and gimbal geometry, in view units (millimetres). These
    // come from the world's [view.body]/[view.sensor_pod]/[view.gimbal] tables;
    // the defaults only apply when a world declares no view parts.
    property real bodyPartY: 150
    property real bodyPartScaleX: 1.6
    property real bodyPartScaleY: 0.6
    property real bodyPartScaleZ: 2.0
    property real podY: 188
    property real podZ: -55
    property real podScaleX: 0.55
    property real podScaleY: 0.32
    property real podScaleZ: 0.55
    property real gimbalY: 214
    property real gimbalZ: -55
    property real gimbalBaseY: 209
    property real primaryPivotX: 0
    property real primaryPivotY: 0
    property real primaryPivotZ: 0
    property real bodyRoll: 0
    property real bodyPitch: 0
    property real bodyLift: 0
    property real bodyYaw: 0
    property real bodyX: 0
    property real bodyZ: 0
    // The snapshot stream arrives around 30 Hz; short linear behaviours let
    // the render loop interpolate body translation and turning between
    // samples instead of stepping once per network frame.
    Behavior on bodyX { NumberAnimation { duration: 34; easing.type: Easing.Linear } }
    Behavior on bodyZ { NumberAnimation { duration: 34; easing.type: Easing.Linear } }
    Behavior on bodyYaw { NumberAnimation { duration: 40; easing.type: Easing.Linear } }
    Behavior on bodyLift { NumberAnimation { duration: 34; easing.type: Easing.Linear } }
    Behavior on bodyRoll { NumberAnimation { duration: 34; easing.type: Easing.Linear } }
    Behavior on bodyPitch { NumberAnimation { duration: 34; easing.type: Easing.Linear } }
    // Eased camera pivot. The robot body keeps the exact pose above; only the
    // camera eases toward it, so the body never lags the physics while the
    // view glides between pose frames. Fed by RobotScene3D.set_pose().
    property real cameraFollowX: 0
    property real cameraFollowZ: 0
    property real cameraDistance: 1100
    // Zoom stays within half to one-and-a-half times the world's framing
    // distance, so the robot can neither fill the viewport nor vanish.
    readonly property real minCameraDistance: Math.max(1, view.cameraDistance * 0.5)
    readonly property real maxCameraDistance: Math.max(view.minCameraDistance, view.cameraDistance * 1.5)
    property real cameraHeight: 150
    // Nothing is shown until a world has been loaded. A viewer that opens before
    // its robot is ready would otherwise draw the built-in profile and then swap
    // to the real one a moment later -- a flash of the wrong device at the wrong
    // scale. set_scene() raises this; nothing lowers it.
    property bool sceneReady: false
    property real cameraPitch: -24
    // Live view direction, mirrored from the orbit node for the GUI's event
    // bindings. OrbitCameraController writes orbit.eulerRotation directly,
    // breaking any binding on it, so these are assigned from its change signal.
    // The values stay in the orbit frame, the same frame gimbalYaw/gimbalPitch
    // use, so a binding can hand them to a head PTU unchanged. Body heading is
    // the other way round; set_pose() mirrors it before it reaches bodyYaw.
    property real cameraYawDeg: 0
    property real cameraPitchDeg: -24
    anchors.fill: parent
    camera: camera
    environment: SceneEnvironment {
        clearColor: view.backgroundColor
        backgroundMode: SceneEnvironment.Color
        // FXAA resolves edges in one pass instead of 4x/8x MSAA: the scene is
        // full of many small models, so multisample fill cost dominated.
        antialiasingMode: SceneEnvironment.FXAA
    }

    // Orbit rig: OrbitCameraController rotates the node given to ``origin``, so
    // the camera hangs on this pivot and circles the robot. Pointing ``origin``
    // at the robot node instead spins the robot in place and the floor never
    // appears to move. ``follow`` keeps the pivot on the walking robot so the
    // ground slides past instead of the robot leaving the frame.
    Node {
        id: follow
        objectName: "cameraFollow"
        x: view.cameraFollowX
        z: view.cameraFollowZ
        Node {
            id: orbit
            objectName: "cameraOrbit"
            y: view.cameraHeight
            eulerRotation.x: view.cameraPitch
            onEulerRotationChanged: view.limitOrbit()
            onYChanged: view.limitOrbit()
            PerspectiveCamera {
                id: camera
                objectName: "orbitCamera"
                position: Qt.vector3d(0, 0, view.cameraDistance)
                onZChanged: view.limitOrbit()
                // Camera-space sky at the far plane: depth testing keeps the bolt
                // behind the world. Only redraw the texture for a new strike.
                Model {
                    objectName: "skyLightning"
                    source: "#Rectangle"
                    z: -camera.clipFar * 0.985
                    readonly property real span: -2 * z * Math.tan(camera.fieldOfView * Math.PI / 360)
                    scale: Qt.vector3d(span * view.width / Math.max(1, view.height) / 100, span / 100, 1)
                    visible: view.lightning > 0 && view.lightningPaths.length > 0
                    opacity: view.lightning
                    castsShadows: false
                    receivesShadows: false
                    materials: DefaultMaterial {
                        lighting: DefaultMaterial.NoLighting
                        diffuseMap: Texture {
                            sourceItem: Canvas {
                                width: 1280
                                height: 800
                                property var paths: view.lightningPaths
                                onPathsChanged: requestPaint()
                                onPaint: {
                                    const ctx = getContext("2d")
                                    ctx.clearRect(0, 0, width, height)
                                    ctx.lineJoin = "round"
                                    ctx.lineCap = "round"
                                    const layers = [[30, "rgba(66,107,255,0.10)"],
                                                    [13, "rgba(61,105,245,0.24)"],
                                                    [6, "rgba(86,157,255,0.78)"], [3, "#faffff"]]
                                    for (const layer of layers) {
                                        ctx.strokeStyle = layer[1]
                                        for (let i = 0; i < paths.length; ++i) {
                                            const path = paths[i]
                                            ctx.lineWidth = layer[0] * (i ? 0.45 : 1)
                                            ctx.beginPath()
                                            ctx.moveTo(path[0][0] * width, path[0][1] * height)
                                            for (let j = 1; j < path.length; ++j)
                                                ctx.lineTo(path[j][0] * width, path[j][1] * height)
                                            ctx.stroke()
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    property real lightIntensity: 1.0
    readonly property real ambientLevel: Math.min(1.0, (80 / 255) * lightIntensity)
    DirectionalLight {
        objectName: "worldKeyLight"
        castsShadow: true
        shadowMapQuality: Light.ShadowMapQualityMedium
        shadowMapFar: Math.max(6000, view.cameraDistance + view.floorSpan * 100)
        shadowFactor: 70
        eulerRotation.x: -50; eulerRotation.y: 35; brightness: 1.4 * view.lightIntensity
        ambientColor: Qt.rgba(view.ambientLevel, view.ambientLevel, view.ambientLevel, 1)
    }
    DirectionalLight {
        objectName: "worldFillLight"
        eulerRotation.x: -120
        eulerRotation.y: -40
        brightness: 0.5 * view.lightIntensity
        color: "#7aa2ff"
    }

    // One continuous fall per alive -> dead edge. Repeated snapshots do not
    // restart it, and revival cancels it without playing the fall backwards.
    component SpiderFall: QtObject {
        required property bool dead
        id: fallState
        property real phase: 0
        property NumberAnimation timeline: NumberAnimation {
            target: fallState; property: "phase"; from: 0; to: 1; duration: 560
        }
        onDeadChanged: {
            if (dead) timeline.restart()
            else { timeline.stop(); phase = 0 }
        }
        Component.onCompleted: if (dead) { timeline.stop(); phase = 1 }
        readonly property real recoil: Math.sin(Math.PI * Math.min(1, phase / 0.32))
        readonly property real roll: view.auraSmoothstep((phase - 0.12) / 0.54)
        readonly property real bounce: Math.sin(Math.PI * view.auraClamp01((phase - 0.66) / 0.34))
        readonly property real tilt: 88 * roll - 7 * recoil - 9 * bounce
        readonly property real lift: 158 * Math.sin(roll * Math.PI / 2) + 27 * recoil + 15 * bounce
        readonly property real curl: view.auraSmoothstep((phase - 0.07) / 0.55) - 0.12 * bounce
    }

    // The quadruped is drawn from these delegates rather than from the part
    // table, so it only shows when a world actually has legs. A world without
    // them -- a planter, a lone camera -- draws its own parts and nothing else.
    Node {
        id: robot
        visible: view.sceneLegs.length > 0 && !view.articulatedPrimary
        objectName: "robotRoot"
        readonly property bool deadMonster: view.primaryDead
        property SpiderFall fall: SpiderFall { dead: robot.deadMonster }
        readonly property real deathTilt: fall.tilt
        position: Qt.vector3d(view.bodyX,
                              view.bodyLift + fall.lift * view.primaryScale,
                              view.bodyZ)
        rotation: Quaternion.fromEulerAngles(view.bodyPitch, view.bodyYaw, view.bodyRoll)
                  .times(Quaternion.fromEulerAngles(0, 0, robot.deathTilt))
        // The pod and gimbal are decorations relative to the chassis centre.
        readonly property real originY: 0

        SurfaceModel {
            objectName: "chassisBox"
            y: view.bodyPartY - robot.originY
            scale: Qt.vector3d(view.bodyPartScaleX, view.bodyPartScaleY, view.bodyPartScaleZ)
            materials: PartMaterial {
                surface: view.robotTextures.body || ""
                fallbackColor: "#2563eb"
                metalness: 0.5
                roughness: 0.35
            }
        }
        // front sensor pod
        SurfaceModel {
            y: view.podY - robot.originY
            z: view.podZ
            scale: Qt.vector3d(view.podScaleX, view.podScaleY, view.podScaleZ)
            materials: PartMaterial {
                surface: view.robotTextures.sensor_pod || ""
                fallbackColor: "#22d3ee"
                metalness: 0.6
                roughness: 0.25
            }
        }

        // 2-DOF pan/tilt gimbal, mounted on the front sensor pod:
        //   pod -> pedestal (fixed) -> yaw drum + U-yoke -> pitch axles -> camera
        // The camera hangs between the yoke arms, so panning swings it on an arc
        // and tilting nods it about the axles instead of spinning a solid box.
        Model {
            source: "#Cylinder"
            y: view.gimbalBaseY - robot.originY
            z: view.gimbalZ
            scale: Qt.vector3d(0.30 * view.primaryScale, 0.10 * view.primaryScale,
                               0.30 * view.primaryScale)
            materials: PrincipledMaterial {
                baseColor: "#0f172a"
                metalness: 0.6
                roughness: 0.4
            }
        }
        Node {
            id: gimbalYawNode
            y: view.gimbalY - robot.originY
            z: view.gimbalZ
            scale: Qt.vector3d(view.primaryScale, view.primaryScale, view.primaryScale)
            eulerRotation.y: view.gimbalYaw

            Model {
                source: "#Cylinder"
                y: 3
                scale: Qt.vector3d(0.28, 0.06, 0.28)
                materials: PrincipledMaterial {
                    baseColor: "#1f2937"
                    metalness: 0.7
                    roughness: 0.3
                }
            }
            Model {
                source: "#Cube"
                y: 8
                scale: Qt.vector3d(0.42, 0.05, 0.22)
                materials: PrincipledMaterial {
                    baseColor: "#334155"
                    metalness: 0.6
                    roughness: 0.35
                }
            }
            Model {
                source: "#Cube"
                position: Qt.vector3d(-19, 26, 0)
                scale: Qt.vector3d(0.05, 0.36, 0.08)
                materials: PrincipledMaterial {
                    baseColor: "#334155"
                    metalness: 0.6
                    roughness: 0.35
                }
            }
            Model {
                source: "#Cube"
                position: Qt.vector3d(19, 26, 0)
                scale: Qt.vector3d(0.05, 0.36, 0.08)
                materials: PrincipledMaterial {
                    baseColor: "#334155"
                    metalness: 0.6
                    roughness: 0.35
                }
            }
            Node {
                id: gimbalPitchNode
                y: 32
                eulerRotation.x: view.gimbalPitch

                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(-16, 0, 0)
                    eulerRotation.z: 90
                    scale: Qt.vector3d(0.05, 0.08, 0.05)
                    materials: PrincipledMaterial {
                        baseColor: "#94a3b8"
                        metalness: 0.8
                        roughness: 0.25
                    }
                }
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(16, 0, 0)
                    eulerRotation.z: 90
                    scale: Qt.vector3d(0.05, 0.08, 0.05)
                    materials: PrincipledMaterial {
                        baseColor: "#94a3b8"
                        metalness: 0.8
                        roughness: 0.25
                    }
                }
                SurfaceModel {
                    meshScale: view.primaryScale
                    scale: Qt.vector3d(0.28, 0.24, 0.30)
                    materials: PartMaterial {
                        surface: view.robotTextures.gimbal || ""
                        fallbackColor: "#1e293b"
                        metalness: 0.5
                        roughness: 0.45
                    }
                }
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(0, 0, -22)
                    eulerRotation.x: 90
                    scale: Qt.vector3d(0.22, 0.14, 0.22)
                    materials: PrincipledMaterial {
                        baseColor: "#0ea5e9"
                        metalness: 0.4
                        roughness: 0.2
                    }
                }
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(0, 0, -29.5)
                    eulerRotation.x: 90
                    scale: Qt.vector3d(0.14, 0.02, 0.14)
                    materials: PrincipledMaterial {
                        baseColor: "#e0f2fe"
                        metalness: 0.1
                        roughness: 0.05
                    }
                }
                // power LED on the back plate: the mount also reads from behind
                Model {
                    source: "#Sphere"
                    position: Qt.vector3d(0, 6, 15.5)
                    scale: Qt.vector3d(0.045, 0.045, 0.045)
                    materials: PrincipledMaterial {
                        baseColor: "#fbbf24"
                        emissiveFactor: Qt.vector3d(0.9, 0.6, 0.15)
                        roughness: 0.4
                    }
                }
            }
        }

        // four legs: the hip servo's shaft is horizontal, so the commanded hip
        // angle swings the leg fore/aft about the chassis X axis. The arm is
        // fixed outboard; the leg is one rigid limb ending in a claw (the third
        // servo opens/closes it).
        Repeater3D {
            model: view.sceneLegs.length
            delegate: Node {
                property var conf: view.sceneLegs[index]
                position: Qt.vector3d(conf.x, conf.y, conf.z)

                // Link lengths in millimetres, from the world. A Cube or
                // Cylinder is 100 units tall, so a length maps to scale/100.
                property real armLength: conf.armLength
                // The whole span from the hip pivot to the claw tip, fitted by
                // the world so the neutral toes rest on the floor. Older
                // snapshots without it fall back to the physical limb length.
                property real dropLength: conf.dropLength !== undefined
                                          ? conf.dropLength : conf.limbLength
                // The claws are a fixed visual size; the shin takes the rest.
                // Counting the claws twice would put the foot short of the
                // floor by half their length.
                property real clawLength: conf.clawLength !== undefined
                                          ? conf.clawLength : 26 * view.primaryScale
                property real shinLength: Math.max(8 * view.primaryScale, dropLength - clawLength)
                // The neutral thigh lean (world physics.splay). It shortens
                // the vertical reach of both the shin and the claws.
                property real thighTilt: conf.splay !== undefined ? conf.splay : 10

                // hip servo body, fixed to the chassis, shaft along X
                Model {
                    source: "#Cube"
                    y: -10 * view.primaryScale
                    scale: Qt.vector3d(0.30 * view.primaryScale, 0.18 * view.primaryScale,
                                       0.20 * view.primaryScale)
                    materials: PrincipledMaterial {
                        baseColor: "#1f2937"
                        metalness: 0.6
                        roughness: 0.4
                    }
                }
                Node {
                    y: -12 * view.primaryScale
                    // The hip swings its whole leg around a vertical shaft, so
                    // the foot travels in the floor plane. Turning it about a
                    // horizontal axis would lift the leg instead, which reads
                    // as the body collapsing onto a flattened stance.
                    eulerRotation.y: view.hipDelta(conf.id) * (1 - robot.fall.curl)

                    Model {
                        source: "#Cylinder"
                        eulerRotation.z: 90
                        scale: Qt.vector3d(0.09 * view.primaryScale, 0.10 * view.primaryScale,
                                           0.09 * view.primaryScale)
                        materials: PrincipledMaterial {
                            baseColor: "#94a3b8"
                            metalness: 0.8
                            roughness: 0.25
                        }
                    }
                    Node {
                        eulerRotation.y: conf.yaw

                        SurfaceModel {
                            position: Qt.vector3d(armLength / 2, -6 * view.primaryScale, 0)
                            readonly property real widthScale: conf.hipDiameter
                                ? conf.hipDiameter / 100 : 0.09 * view.primaryScale
                            scale: Qt.vector3d(armLength / 100,
                                               conf.hipDiameter ? widthScale : 0.08 * view.primaryScale,
                                               widthScale)
                            materials: PartMaterial {
                                surface: view.robotTextures[conf.id + ".hip"] || ""
                                fallbackColor: "#475569"
                                metalness: 0.7
                                roughness: 0.35
                            }
                        }
                        Node {
                            position: Qt.vector3d(armLength, 0, 0)
                            // Servo.lua reverses the thigh servos (max<0): physical
                            // 180 deg is vertical/standing; smaller angles lift it.
                            // Measured from this leg's own neutral (the spec's
                            // thighNeutral), so forward-mounted legs whose rest is
                            // 0 deg stand the same way as reversed ones at 180.
                            eulerRotation.z: (thighTilt + view.thighDelta(conf.id)) * (1 - robot.fall.curl)
                                             - 62 * robot.fall.curl

                            SurfaceModel {
                                shape: "cylinder"
                                y: -shinLength / 2
                                readonly property real widthScale: conf.thighDiameter
                                    ? conf.thighDiameter / 100 : 0.10 * view.primaryScale
                                scale: Qt.vector3d(widthScale, shinLength / 100, widthScale)
                                materials: PartMaterial {
                                    surface: view.robotTextures[conf.id + ".thigh"] || ""
                                    fallbackColor: "#9aa7b4"
                                    metalness: 0.7
                                    roughness: 0.4
                                }
                            }
                            Node {
                                y: -shinLength
                                SurfaceModel {
                                    shape: "cylinder"
                                    y: -4 * view.primaryScale
                                    scale: Qt.vector3d(0.16 * view.primaryScale, 0.10 * view.primaryScale,
                                                       0.16 * view.primaryScale)
                                    materials: PartMaterial {
                                        surface: view.robotTextures[conf.id + ".palm"] || ""
                                        fallbackColor: "#334155"
                                        metalness: 0.6
                                        roughness: 0.4
                                    }
                                }
                                Node {
                                    eulerRotation.z: view.clawOf(conf.id) * 0.5 * (1 - robot.fall.curl)
                                    SurfaceModel {
                                        position: Qt.vector3d(0, -clawLength / 2, 0)
                                        scale: Qt.vector3d(0.07 * view.primaryScale, clawLength / 100,
                                                           0.10 * view.primaryScale)
                                        materials: PartMaterial {
                                            surface: view.robotTextures[conf.id + ".left"] || ""
                                            fallbackColor: "#94a3b8"
                                            metalness: 0.8
                                            roughness: 0.3
                                        }
                                    }
                                }
                                Node {
                                    eulerRotation.z: -view.clawOf(conf.id) * 0.5 * (1 - robot.fall.curl)
                                    SurfaceModel {
                                        position: Qt.vector3d(0, -clawLength / 2, 0)
                                        scale: Qt.vector3d(0.07 * view.primaryScale, clawLength / 100,
                                                           0.10 * view.primaryScale)
                                        materials: PartMaterial {
                                            surface: view.robotTextures[conf.id + ".right"] || ""
                                            fallbackColor: "#94a3b8"
                                            metalness: 0.8
                                            roughness: 0.3
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    property color backgroundColor: "#edf0f3"
    property string floorTexture: ""
    property real tileSize: 1.0
    // White tiles remain the fallback; textured floors supply their own seams.
    readonly property real floorSpan: Math.max(1, gridLines - 1) * gridStep / 100
    readonly property real seam: Math.max(0.008, Math.min(0.03, gridStep * 0.00012))
    Model {
        source: "#Rectangle"
        y: 0
        objectName: "worldFloor"
        castsShadows: false
        receivesShadows: true
        scale: Qt.vector3d(view.floorSpan, view.floorSpan, 1)
        eulerRotation.x: -90
        materials: PrincipledMaterial {
            objectName: "floorMaterial"
            baseColor: "#ffffff"
            baseColorMap: view.floorTexture ? groundMap : null
            lighting: PrincipledMaterial.FragmentLighting
            Texture {
                id: groundMap
                objectName: "groundMap"
                source: view.floorTexture
                tilingModeHorizontal: Texture.Repeat
                tilingModeVertical: Texture.Repeat
                scaleU: view.floorSpan * 0.1 / view.tileSize
                scaleV: scaleU
                positionU: -scaleU / 2
                positionV: -scaleV / 2
                generateMipmaps: true
                mipFilter: Texture.Linear
            }
            roughness: 0.95
            cullMode: Material.NoCulling
        }
    }
    Node {
        objectName: "floorSeams"
        visible: !view.floorTexture
        y: 1
        Repeater3D {
            model: view.gridLines
            delegate: Model {
                source: "#Cube"
                position: Qt.vector3d(0, 0, (index - view.gridHalf) * view.gridStep)
                scale: Qt.vector3d(view.floorSpan, 0.004, view.seam)
                castsShadows: false
                materials: PrincipledMaterial { baseColor: "#090909"; lighting: PrincipledMaterial.NoLighting }
            }
        }
        Repeater3D {
            model: view.gridLines
            delegate: Model {
                source: "#Cube"
                position: Qt.vector3d((index - view.gridHalf) * view.gridStep, 0, 0)
                scale: Qt.vector3d(view.seam, 0.004, view.floorSpan)
                castsShadows: false
                materials: PrincipledMaterial { baseColor: "#090909"; lighting: PrincipledMaterial.NoLighting }
            }
        }
    }

    // The props a world declares: camera pillars, floor markers. A world with
    // none -- a lone planter -- draws no markers at all, where before every
    // world got the quadruped's, sized for a two-metre robot and so wide on a
    // 14 cm planter that they covered it.
    Repeater3D {
        model: view.sceneProps
        delegate: Model {
            required property var modelData
            property var prop: modelData
            source: view.propSource(prop && prop.kind === "camera_pillar" ? "cylinder"
                                                                          : "cylinder")
            position: view.propPosition(prop ? prop.px : 0, prop ? prop.py : 0,
                                        prop ? prop.pz : 0)
            scale: Qt.vector3d(prop ? prop.sx : 1, prop ? prop.sy : 1, prop ? prop.sz : 1)
            materials: PrincipledMaterial {
                baseColor: view.propColor(prop ? prop.color : undefined)
                roughness: 0.8
            }
        }
    }

    // Everything the world declares as a scene part: a smart planter, a camera
    // pillar, whatever a spec describes. The quadruped draws itself from the
    // leg delegates, so a world with no legs -- a planter -- appears through
    // this repeater alone.
    // Shared instance-part bindings: one per-instance channel (reading
    // item.revision subscribes only to the part's own instance), folded pose
    // and shadow culling for pieces too small to matter in the shadow map.
    component ScenePartBase: SurfaceModel {
        required property var modelData
        readonly property var livePose: {
            const store = view.instanceTransformStore
            if (!store || !modelData.instanceId) return null
            const item = store.instance(modelData.instanceId)
            if (!item) return null
            const pose = item.revision >= 0 ? item.part(modelData.id) : null
            return pose && pose.position ? pose : null
        }
        objectName: modelData.id
        shape: modelData.primitive
        surface: modelData
        castsShadows: modelData.castsShadow !== false
        receivesShadows: modelData.castsShadow !== false
        property real foldProgress: 0
        readonly property real curl: modelData.folded ? foldProgress : 0
        position: {
            const p = livePose ? Qt.vector3d(...livePose.position)
                               : view.propPosition(modelData.px, modelData.py, modelData.pz)
            if (!curl) return p
            return p.times(1 - curl).plus(Qt.vector3d(...modelData.folded.position).times(curl))
        }
        rotation: {
            const q = livePose ? view.worldRotation(livePose.quat)
                               : modelData.quat ? view.worldRotation(modelData.quat) : Qt.quaternion(1, 0, 0, 0)
            if (!curl) return q
            const end = view.worldRotation(modelData.folded.quat)
            const weight = q.dotProduct(end) < 0 ? -curl : curl
            return q.times(1 - curl).plus(end.times(weight)).normalized()
        }
        scale: view.propScale(modelData.sx, modelData.sy, modelData.sz)
    }
    // Aura-capable parts (or world parts tied to the primary aura) keep a
    // per-part material so their emissive factor can follow the aura.
    component ScenePart: ScenePartBase {
        property string auraId: ""
        materials: PartMaterial {
            surface: modelData
            auraKey: modelData.instanceId || auraId
            fallbackColor: modelData.color.startsWith("#") ? modelData.color : view.propColor(modelData.color)
            metalness: 0.1
            roughness: 0.85
        }
    }
    // Everything that can never glow uses the cached shared material.
    component SharedScenePart: ScenePartBase {
        readonly property color lookColor: modelData.color.startsWith("#") ? modelData.color
                                                                          : view.propColor(modelData.color)
        materials: view.sharedPartMaterial(modelData, lookColor)
    }

    Repeater3D {
        model: view.sceneParts
        delegate: ScenePart { auraId: view.primaryAuraId }
    }

    // Primary articulated characters share the instance death pose: rotating
    // around their ground letter pivot lays them on their side without moving
    // the simulated pose. The inner offset cancels the alive transform.
    Node {
        id: primaryFall
        objectName: "primaryFall"
        property real deathTilt: view.primaryDead && view.articulatedPrimary ? 88 : 0
        Behavior on deathTilt {
            NumberAnimation { duration: 420; easing.type: Easing.OutCubic }
        }
        position: Qt.vector3d(view.primaryPivotX,
                              view.primaryPivotY
                              + 173 * Math.sin(deathTilt * Math.PI / 180) * view.primaryScale,
                              view.primaryPivotZ)
        rotation: Quaternion.fromEulerAngles(0, 0, deathTilt)
        Node {
            position: Qt.vector3d(-view.primaryPivotX, -view.primaryPivotY, -view.primaryPivotZ)
            Repeater3D {
                model: view.articulatedModels
                delegate: SurfaceModel {
                    required property var modelData
                    readonly property var partPose: Object.prototype.hasOwnProperty.call(view.articulatedTransforms, modelData.id)
                                                    ? view.articulatedTransforms[modelData.id] : null
                    objectName: "articulated-" + modelData.id
                    visible: !!partPose
                    castsShadows: modelData.castsShadow !== false
                    receivesShadows: modelData.castsShadow !== false
                    shape: modelData.primitive
                    surface: modelData
                    position: partPose ? Qt.vector3d(partPose.position[0], partPose.position[1], partPose.position[2])
                                       : Qt.vector3d(0, 0, 0)
                    rotation: partPose ? view.worldRotation(partPose.quat) : Qt.quaternion(1, 0, 0, 0)
                    scale: Qt.vector3d(modelData.scale[0], modelData.scale[1], modelData.scale[2])
                    materials: PartMaterial {
                        surface: modelData
                        fallbackColor: modelData.color.startsWith("#") ? modelData.color : view.propColor(modelData.color)
                        roughness: 0.72
                        strikeWeight: modelData.id.indexOf("spear_") === 0 ? 1.0
                                      : ((modelData.id === "left_hand" || modelData.id === "right_hand") ? 0.3 : 0.0)
                    }
                }
            }
        }
    }

    // Strike presentation for the primary spear user: an energy bolt and
    // shock ring ride the spear-head transform, while a ground ring charges
    // under the actor. Everything is driven by snapshot strike progress.
    Node {
        id: strikeAnchor
        objectName: "strikeAnchor"
        readonly property var headPose: view.articulatedTransforms
                                        && Object.prototype.hasOwnProperty.call(view.articulatedTransforms, "spear_head")
                                        ? view.articulatedTransforms["spear_head"] : null
        readonly property real modelScale: view.primaryScale
        readonly property real tipY: 172 * modelScale
        readonly property real charge: view.strikeChargeLevel
        readonly property real thrust: view.strikeThrustLevel
        readonly property real burst: view.strikeBurstLevel
        visible: view.strikeActive && headPose !== null
        position: headPose ? Qt.vector3d(headPose.position[0], headPose.position[1], headPose.position[2])
                           : Qt.vector3d(0, 0, 0)
        rotation: headPose ? view.worldRotation(headPose.quat) : Qt.quaternion(1, 0, 0, 0)

        PointLight {
            objectName: "strikeLight"
            position: Qt.vector3d(0, strikeAnchor.tipY, 0)
            color: "#ffc45e"
            brightness: strikeAnchor.visible
                        ? (strikeAnchor.charge * 1.4 + strikeAnchor.burst * 5.0)
                          * Math.max(0.45, Math.min(1.0, strikeAnchor.modelScale + 0.35)) : 0
            constantFade: 1.0
            linearFade: 0.0
            quadraticFade: 0.04 / Math.max(0.01,
                                           Math.pow(1.9 * Math.max(0.25, strikeAnchor.modelScale), 2))
            castsShadow: false
        }
        Model {
            objectName: "strikeCore"
            source: "#Sphere"
            visible: strikeAnchor.visible
                     && (strikeAnchor.charge + strikeAnchor.thrust + strikeAnchor.burst) > 0.01
            position: Qt.vector3d(0, strikeAnchor.tipY - 48 * strikeAnchor.modelScale, 0)
            readonly property real k: 0.35 + 0.55 * strikeAnchor.charge
                                      + 0.85 * strikeAnchor.thrust + 1.35 * strikeAnchor.burst
            scale: Qt.vector3d(k * 1.5 * strikeAnchor.modelScale,
                               k * 2.2 * strikeAnchor.modelScale,
                               k * 1.5 * strikeAnchor.modelScale)
            castsShadows: false
            materials: PrincipledMaterial {
                lighting: PrincipledMaterial.NoLighting
                baseColor: "#fff0b8"
                emissiveFactor: Qt.vector3d(2.6, 1.75, 0.55)
                opacity: Math.min(0.92, 0.16 * strikeAnchor.charge + 0.42 * strikeAnchor.thrust
                                        + 0.78 * strikeAnchor.burst)
                alphaMode: PrincipledMaterial.Blend
                cullMode: Material.NoCulling
            }
        }
        Model {
            objectName: "strikeStreakOuter"
            source: "#Sphere"
            visible: strikeAnchor.visible && strikeAnchor.thrust > 0.01
            position: Qt.vector3d(0, strikeAnchor.tipY
                                     + (90 + 150 * strikeAnchor.thrust) * strikeAnchor.modelScale, 0)
            readonly property real width: (0.45 + 0.75 * strikeAnchor.thrust
                                           + 0.55 * strikeAnchor.burst) * strikeAnchor.modelScale
            scale: Qt.vector3d(width, (0.45 + 3.5 * strikeAnchor.thrust
                                       + 1.3 * strikeAnchor.burst) * strikeAnchor.modelScale, width)
            castsShadows: false
            materials: PrincipledMaterial {
                lighting: PrincipledMaterial.NoLighting
                baseColor: "#ffae3d"
                emissiveFactor: Qt.vector3d(2.6, 1.15, 0.22)
                opacity: Math.min(0.82, 0.35 * strikeAnchor.thrust + 0.45 * strikeAnchor.burst)
                alphaMode: PrincipledMaterial.Blend
                cullMode: Material.NoCulling
            }
        }
        Model {
            objectName: "strikeStreakCore"
            source: "#Sphere"
            visible: strikeAnchor.visible && strikeAnchor.thrust > 0.01
            position: Qt.vector3d(0, strikeAnchor.tipY
                                     + (70 + 160 * strikeAnchor.thrust) * strikeAnchor.modelScale, 0)
            readonly property real width: (0.15 + 0.24 * strikeAnchor.thrust
                                           + 0.26 * strikeAnchor.burst) * strikeAnchor.modelScale
            scale: Qt.vector3d(width, (0.30 + 4.1 * strikeAnchor.thrust
                                       + 1.4 * strikeAnchor.burst) * strikeAnchor.modelScale, width)
            castsShadows: false
            materials: PrincipledMaterial {
                lighting: PrincipledMaterial.NoLighting
                baseColor: "#fff7dc"
                emissiveFactor: Qt.vector3d(3.0, 2.45, 1.35)
                opacity: Math.min(0.9, 0.72 * strikeAnchor.thrust)
                alphaMode: PrincipledMaterial.Blend
                cullMode: Material.NoCulling
            }
        }
        Node {
            objectName: "strikeBurstRing"
            visible: strikeAnchor.visible && view.strikeRingLife > 0.01
            position: Qt.vector3d(0, strikeAnchor.tipY, 0)
            Repeater3D {
                model: 20
                delegate: Model {
                    required property int index
                    readonly property real angle: index / 20 * Math.PI * 2
                    readonly property real radius: (115 + 540 * view.strikeRingGrowth)
                                                   * strikeAnchor.modelScale
                    readonly property real segLength: 2 * Math.PI * radius / 20 * 1.18
                    readonly property real thin: Math.max(0.5, strikeAnchor.modelScale)
                    source: "#Cube"
                    position: Qt.vector3d(Math.cos(angle) * radius, 0, Math.sin(angle) * radius)
                    eulerRotation.y: -angle * 180 / Math.PI - 90
                    scale: Qt.vector3d(segLength / 100, 0.09 * thin, 0.18 * thin)
                    castsShadows: false
                    materials: PrincipledMaterial {
                        lighting: PrincipledMaterial.NoLighting
                        baseColor: "#ffd27a"
                        emissiveFactor: Qt.vector3d(2.8, 1.7, 0.55)
                        opacity: 0.85 * view.strikeRingLife
                        alphaMode: PrincipledMaterial.Blend
                        cullMode: Material.NoCulling
                    }
                }
            }
        }
        Repeater3D {
            model: 14
            delegate: Model {
                required property int index
                readonly property real angle: index / 14 * Math.PI * 2 + 0.22
                readonly property real spread: (90 + 500 * view.strikeRingGrowth)
                                               * strikeAnchor.modelScale
                readonly property real lift: ((index % 3) - 1) * spread * 0.12
                readonly property real thin: Math.max(0.5, strikeAnchor.modelScale)
                source: "#Cube"
                visible: strikeAnchor.visible && strikeAnchor.burst > 0.01
                position: Qt.vector3d(Math.cos(angle) * spread,
                                      strikeAnchor.tipY + lift,
                                      Math.sin(angle) * spread)
                eulerRotation.y: -angle * 180 / Math.PI
                scale: Qt.vector3d((0.75 + 1.55 * strikeAnchor.burst)
                                   * strikeAnchor.modelScale,
                                   0.13 * thin, 0.13 * thin)
                castsShadows: false
                materials: PrincipledMaterial {
                    lighting: PrincipledMaterial.NoLighting
                    baseColor: "#ffe6a6"
                    emissiveFactor: Qt.vector3d(3.0, 2.0, 0.55)
                    opacity: Math.min(0.95, strikeAnchor.burst)
                    alphaMode: PrincipledMaterial.Blend
                    cullMode: Material.NoCulling
                }
            }
        }
    }
    Node {
        id: strikeGround
        objectName: "strikeGround"
        readonly property var actor: view.primaryActor
        readonly property real modelScale: view.primaryScale
        readonly property real charge: view.strikeChargeLevel
        readonly property real ring: view.strikeRingLife
        readonly property real growth: view.strikeRingGrowth
        visible: view.strikeActive && actor !== null && (charge + ring) > 0.01
        position: actor ? view.propPosition(actor.x, actor.y + 0.004, actor.z)
                        : Qt.vector3d(0, 0, 0)
        Model {
            objectName: "strikeGroundPool"
            source: "#Cylinder"
            visible: strikeGround.visible
            readonly property real radius: (120 + 390 * strikeGround.growth)
                                           * strikeGround.modelScale
            scale: Qt.vector3d(2 * radius / 100,
                               0.015 * Math.max(0.5, strikeGround.modelScale),
                               2 * radius / 100)
            castsShadows: false
            materials: PrincipledMaterial {
                lighting: PrincipledMaterial.NoLighting
                baseColor: "#ffb347"
                emissiveFactor: Qt.vector3d(1.7, 0.85, 0.22)
                opacity: 0.18 * strikeGround.charge + 0.20 * strikeGround.ring
                alphaMode: PrincipledMaterial.Blend
                cullMode: Material.NoCulling
            }
        }
        Repeater3D {
            model: 16
            delegate: Model {
                required property int index
                readonly property real angle: index / 16 * Math.PI * 2
                readonly property real radius: (120 + 430 * strikeGround.growth)
                                               * strikeGround.modelScale
                readonly property real segLength: 2 * Math.PI * radius / 16 * 1.18
                readonly property real thin: Math.max(0.5, strikeGround.modelScale)
                source: "#Cube"
                position: Qt.vector3d(Math.cos(angle) * radius, 3, Math.sin(angle) * radius)
                eulerRotation.y: -angle * 180 / Math.PI - 90
                scale: Qt.vector3d(segLength / 100, 0.07 * thin, 0.16 * thin)
                castsShadows: false
                materials: PrincipledMaterial {
                    lighting: PrincipledMaterial.NoLighting
                    baseColor: "#ffd27a"
                    emissiveFactor: Qt.vector3d(2.6, 1.55, 0.45)
                    opacity: Math.max(0.55 * strikeGround.charge, 0.72 * strikeGround.ring)
                    alphaMode: PrincipledMaterial.Blend
                    cullMode: Material.NoCulling
                }
            }
        }
    }

    // Instance roots live in world space, outside the moving robot node.
    Repeater3D {
        id: instanceRepeater
        model: view.sceneInstances
        delegate: Node {
            id: instanceRoot
            required property var modelData
            objectName: modelData.id
            scale: Qt.vector3d(modelData.scale, modelData.scale, modelData.scale)
            readonly property var pose: Object.prototype.hasOwnProperty.call(view.instancePoses, modelData.id)
                                         ? view.instancePoses[modelData.id] : null
            readonly property var basePosition: pose
                                                 ? pose.position
                                                 : [modelData.px, modelData.py, modelData.pz]
            readonly property var baseRotation: pose
                                                ? Qt.quaternion(pose.quat[0], pose.quat[1],
                                                                pose.quat[2], pose.quat[3])
                                                : Qt.quaternion(Math.cos(modelData.yaw * Math.PI / 360), 0,
                                                                Math.sin(modelData.yaw * Math.PI / 360), 0)
            readonly property bool deadMonster: !!view.deadMonsters[modelData.id]
            readonly property bool spiderRig: modelData.parts.some(part => !!part.folded)
            readonly property var attackPose: view.monsterAttacks[modelData.id] || null
            readonly property real attackLunge: spiderRig && !deadMonster && attackPose
                                                ? Number(attackPose.lunge || 0) : 0
            readonly property real attackLift: spiderRig && !deadMonster && attackPose
                                               ? Number(attackPose.lift || 0) : 0
            readonly property real attackPitch: spiderRig && !deadMonster && attackPose
                                                ? Number(attackPose.pitch || 0) : 0
            // One per-instance boolean; batched instances draw no QML Models.
            readonly property bool useQmlParts: !view.instancedIds[modelData.id]
            property SpiderFall fall: SpiderFall { dead: instanceRoot.deadMonster && instanceRoot.spiderRig }
            property real deathTilt: spiderRig ? fall.tilt : (deadMonster ? 88 : 0)
            Behavior on deathTilt {
                enabled: !spiderRig
                NumberAnimation { duration: 420; easing.type: Easing.OutCubic }
            }
            position: Qt.vector3d(basePosition[0] * 1000,
                                  basePosition[1] * 1000
                                  + (spiderRig ? fall.lift : 173 * Math.sin(deathTilt * Math.PI / 180))
                                    * modelData.scale,
                                  basePosition[2] * 1000)
            rotation: baseRotation.times(Quaternion.fromEulerAngles(0, 0, instanceRoot.deathTilt))
            Node {
                id: attackRig
                position: Qt.vector3d(0, instanceRoot.attackLift, -instanceRoot.attackLunge)
                rotation: Quaternion.fromEulerAngles(instanceRoot.attackPitch, 0, 0)
                Repeater3D {
                    model: instanceRoot.useQmlParts
                           ? instanceRoot.modelData.parts.filter(part => !part.emissive) : []
                    delegate: SharedScenePart {
                        foldProgress: {
                            if (!modelData.folded || !view.deadMonsters[modelData.instanceId]) return 0
                            if (modelData.ownerIndex >= instanceRepeater.count) return 0
                            const owner = instanceRepeater.objectAt(modelData.ownerIndex)
                            return owner ? owner.fall.curl : 0
                        }
                    }
                }
                Repeater3D {
                    model: instanceRoot.useQmlParts
                           ? instanceRoot.modelData.parts.filter(part => !!part.emissive) : []
                    delegate: ScenePart {
                        auraId: modelData.instanceId || ""
                        foldProgress: {
                            if (!modelData.folded || !view.deadMonsters[modelData.instanceId]) return 0
                            if (modelData.ownerIndex >= instanceRepeater.count) return 0
                            const owner = instanceRepeater.objectAt(modelData.ownerIndex)
                            return owner ? owner.fall.curl : 0
                        }
                    }
                }
            }
        }
    }

    // Batched instance parts: each Model draws every live instance in its
    // batch from a GPU instance table, carrying the world transform that
    // instanceBatches' owner (scene3d.py) composes each snapshot.
    Repeater3D {
        id: instanceBatchRepeater
        model: view.instanceBatches
        delegate: Model {
            required property var modelData
            readonly property color lookColor: modelData.color.startsWith("#")
                                                ? modelData.color : view.propColor(modelData.color)
            objectName: "instanceBatch-" + modelData.id
            source: modelData.texture ? "" : view.propSource(modelData.primitive)
            geometry: modelData.texture && view.surfaceFactory && modelData.sx
                      ? view.surfaceFactory.mesh(modelData.texture, modelData.primitive,
                                                 Qt.vector3d(modelData.sx, modelData.sy, modelData.sz),
                                                 modelData.tileWidth)
                      : null
            instancing: modelData.instancing
            castsShadows: modelData.castsShadow !== false
            receivesShadows: modelData.castsShadow !== false
            materials: view.sharedPartMaterial(modelData, lookColor)
        }
    }

    // Timed actor auras play in three stages driven by snapshot progress:
    // 1) the actor's body is lit and a halo ring expands quickly on the floor,
    // 2) once the ring reaches full radius the actor becomes a light source
    //    (bright body, local PointLight and translucent glow sphere) while the
    //    ring fades and the floor pool stays,
    // 3) everything fades out near the end of the aura duration.
    // Fixed slots keep delegate bindings live as the snapshot's active aura list
    // changes; slots without an entry stay hidden and unlit.
    Repeater3D {
        model: 32
        delegate: Node {
            id: auraRoot
            required property int index
            readonly property var auraData: index < view.auras.length ? view.auras[index] : null
            readonly property string auraId: auraData ? (auraData.id || "") : ""
            readonly property real progress: auraData ? Number(auraData.progress || 0) : 0
            readonly property real amount: auraData ? view.auraEnvelope(progress) : 0
            readonly property real intensity: auraData && auraData.intensity !== undefined
                                              ? Number(auraData.intensity) : 0
            readonly property real colorIntensity: Math.min(1, Math.max(0, intensity))
            readonly property real strength: colorIntensity * amount
            readonly property real sourceRamp: auraData
                                               ? view.auraSmoothstep((progress - 0.18) / 0.12) : 0
            readonly property real sourceLevel: auraData ? view.auraSource(progress) : 0
            readonly property real ringLevel: auraData ? view.auraRingLife(progress) : 0
            readonly property real ringGrowth: auraData ? view.auraRingGrow(progress) : 0
            readonly property real radius: auraData && auraData.radius !== undefined
                                           ? Number(auraData.radius) : 0.8
            readonly property real auraX: auraData ? Number(auraData.x || 0) : 0
            readonly property real auraY: auraData && auraData.y !== undefined
                                          ? Number(auraData.y) : 0.2
            readonly property real auraZ: auraData ? Number(auraData.z || 0) : 0
            readonly property real red: auraData && auraData.r !== undefined ? Number(auraData.r) : 1
            readonly property real green: auraData && auraData.g !== undefined ? Number(auraData.g) : 1
            readonly property real blue: auraData && auraData.b !== undefined ? Number(auraData.b) : 1
            readonly property color auraColor: auraData && auraData.color ? auraData.color : "#ffd166"
            readonly property real haloRadius: radius * (0.08 + 0.92 * ringGrowth)
            readonly property real glowRadius: Math.max(0.06, radius * (0.18 + 0.12 * sourceRamp))
            objectName: "aura-" + auraId
            visible: auraData !== null && strength > 0.001
            position: view.propPosition(auraX, 0.0, auraZ)
            PointLight {
                objectName: "auraLight-" + auraRoot.auraId
                position: Qt.vector3d(0, auraRoot.auraY * 1000, 0)
                color: auraRoot.auraColor
                brightness: Math.max(0, auraRoot.intensity * auraRoot.sourceLevel * 3.0)
                constantFade: 1.0
                linearFade: 0.0
                // Scene units are millimetres and Qt scales quadraticFade by
                // 0.0001, so 0.04/r^2 gives ~1/(1+4) at distance=radius (m).
                quadraticFade: 0.04 / Math.max(0.01, auraRoot.radius * auraRoot.radius)
                castsShadow: false
            }
            Model {
                objectName: "auraGlow-" + auraRoot.auraId
                visible: auraRoot.sourceLevel > 0.001
                source: "#Sphere"
                position: Qt.vector3d(0, auraRoot.auraY * 1000, 0)
                scale: Qt.vector3d(20 * auraRoot.glowRadius, 20 * auraRoot.glowRadius,
                                   20 * auraRoot.glowRadius)
                castsShadows: false
                materials: PrincipledMaterial {
                    lighting: PrincipledMaterial.NoLighting
                    baseColor: auraRoot.auraColor
                    emissiveFactor: Qt.vector3d(auraRoot.red * 1.6, auraRoot.green * 1.6,
                                                auraRoot.blue * 1.6)
                    opacity: 0.16 * auraRoot.sourceLevel
                    alphaMode: PrincipledMaterial.Blend
                    cullMode: Material.NoCulling
                }
            }
            Model {
                objectName: "auraPool-" + auraRoot.auraId
                source: "#Cylinder"
                position: Qt.vector3d(0, 2, 0)
                scale: Qt.vector3d(20 * auraRoot.haloRadius, 0.02, 20 * auraRoot.haloRadius)
                castsShadows: false
                receivesShadows: false
                materials: PrincipledMaterial {
                    lighting: PrincipledMaterial.NoLighting
                    baseColor: auraRoot.auraColor
                    emissiveFactor: Qt.vector3d(auraRoot.red, auraRoot.green, auraRoot.blue)
                    opacity: 0.10 * auraRoot.strength
                    alphaMode: PrincipledMaterial.Blend
                    cullMode: Material.NoCulling
                }
            }
            Node {
                objectName: "auraRing-" + auraRoot.auraId
                visible: auraRoot.ringLevel > 0.001 && auraRoot.colorIntensity > 0.0
                Repeater3D {
                    model: 16
                    delegate: Model {
                        required property int index
                        readonly property real angle: index * Math.PI * 2 / 16
                        readonly property real radiusMm: auraRoot.haloRadius * 1000
                        readonly property real arcMm: 2 * Math.PI * radiusMm / 16 * 1.35
                        source: "#Cube"
                        position: Qt.vector3d(Math.cos(angle) * radiusMm, 6,
                                             Math.sin(angle) * radiusMm)
                        eulerRotation.y: -angle * 180 / Math.PI - 90
                        scale: Qt.vector3d(arcMm / 100, 0.06,
                                           Math.max(0.08, auraRoot.radius * 0.12))
                        castsShadows: false
                        materials: PrincipledMaterial {
                            lighting: PrincipledMaterial.NoLighting
                            baseColor: auraRoot.auraColor
                            emissiveFactor: Qt.vector3d(auraRoot.red * 1.8, auraRoot.green * 1.8,
                                                        auraRoot.blue * 1.8)
                            opacity: 0.72 * auraRoot.colorIntensity * auraRoot.ringLevel
                            alphaMode: PrincipledMaterial.Blend
                            cullMode: Material.NoCulling
                        }
                    }
                }
            }
        }
    }

    // Overhead nameplates and health bars for human/NPC/monster actors. The
    // layer is a plain 2D item over the 3D scene; positions are projected from
    // world metres via mapFrom3DScene so labels track bodies and camera orbit.
    Item {
        id: nameplateLayer
        objectName: "nameplateLayer"
        width: view.width
        height: view.height
        z: 100
        // Fixed slots keep the 2-D items and their text layout alive; only
        // the slot data changes between frames, so moving actors no longer
        // destroy and rebuild every nameplate delegate at 30 Hz.
        Repeater {
            model: 64
            delegate: Item {
                id: nameplate
                required property int index
                readonly property var modelData: index < view.nameplates.length
                                                ? view.nameplates[index] : null
                readonly property bool shown: modelData !== null
                readonly property vector3d anchor: shown ? view.nameplatePoint(modelData)
                                                         : Qt.vector3d(0, 0, 0)
                readonly property real ratio: shown ? view.nameplateHpRatio(modelData) : 0
                readonly property bool showName: shown && modelData.role !== "monster"
                objectName: shown ? "nameplate-" + modelData.id : ""
                // The player/main actor's nameplate always stays above the others.
                z: shown && modelData.primary ? 100 : 0
                width: showName ? Math.max(64, nameplateName.implicitWidth + 18) : 60
                height: showName ? 32 : 18
                x: anchor.x - width / 2
                y: anchor.y - height
                visible: shown && modelData.alive !== false && anchor.z > 0
                         && anchor.x > -width && anchor.x < view.width + width
                         && anchor.y > -height && anchor.y < view.height + height
                Rectangle {
                    anchors.fill: parent
                    radius: 5
                    color: "#cc0f172a"
                    border.color: nameplate.shown
                                  ? view.nameplateBorder(nameplate.modelData.role) : "transparent"
                    border.width: 1
                }
                Text {
                    id: nameplateName
                    objectName: nameplate.shown ? "nameplateName-" + nameplate.modelData.id : ""
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: 1
                    visible: nameplate.showName
                    text: nameplate.showName ? nameplate.modelData.name : ""
                    color: "#f8fafc"
                    font.pixelSize: 12
                    font.bold: true
                    style: Text.Outline
                    styleColor: "#000000"
                }
                Rectangle {
                    x: 7
                    y: nameplate.showName ? 21 : 6
                    width: parent.width - 14
                    height: 6
                    radius: 3
                    color: "#334155"
                    Rectangle {
                        objectName: nameplate.shown ? "nameplateHp-" + nameplate.modelData.id : ""
                        width: parent.width * nameplate.ratio
                        height: parent.height
                        radius: parent.radius
                        color: view.nameplateHpColor(nameplate.modelData)
                    }
                }
            }
        }
    }

    OrbitCameraController {
        id: orbitController
        objectName: "orbitController"
        anchors.fill: parent
        camera: camera
        origin: orbit
        // Orbit and zoom stay available, but the view may not be panned away
        // from the pivot: the camera always follows the robot.
        panEnabled: false
    }

    // A world states where its camera stands, but the controller owns the
    // camera once the user drags, and it keeps that state across a world swap.
    // Re-frame whenever a new world arrives, so a planter is not viewed from
    // wherever a two-metre robot was last orbited to.
    property bool adjustingOrbit: false
    readonly property real minCameraHeight: 2 // mm above the rendered Y=0 ground

    function limitOrbit() {
        if (adjustingOrbit || !orbit || !camera)
            return
        adjustingOrbit = true
        // The pivot and eye must both stay above the floor. For a positive
        // orbit radius d the eye is at y = pivotY - d * sin(pitch).
        orbit.y = Math.max(minCameraHeight, orbit.y)
        camera.z = Math.min(view.maxCameraDistance, Math.max(view.minCameraDistance, camera.z))
        const available = (orbit.y - minCameraHeight) / camera.z
        const maxPitch = Math.asin(Math.min(1, available)) * 180 / Math.PI
        const angles = orbit.eulerRotation
        const pitch = Math.max(-89.9, Math.min(89.9, maxPitch, angles.x))
        if (pitch !== angles.x)
            orbit.eulerRotation = Qt.vector3d(pitch, angles.y, 0)
        view.cameraYawDeg = orbit.eulerRotation.y
        view.cameraPitchDeg = orbit.eulerRotation.x
        adjustingOrbit = false
    }

    Component.onCompleted: limitOrbit()

    function resetView() {
        adjustingOrbit = true
        orbit.y = view.cameraHeight
        orbit.eulerRotation = Qt.vector3d(view.cameraPitch, 0, 0)
        // Start each world at its closest allowed zoom; the user can still orbit
        // and zoom out with the wheel.
        camera.position = Qt.vector3d(0, 0, view.minCameraDistance)
        adjustingOrbit = false
        limitOrbit()
    }
}