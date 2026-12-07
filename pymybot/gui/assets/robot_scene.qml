import QtQuick
import QtQuick3D
import QtQuick3D.Helpers

// P2 quadruped: four legs standing on the floor + a pan/tilt servo gimbal.
// Exposed to Python: legAngles[4], gimbalYaw, gimbalPitch. The idle gimbal scan
// (view.idleYaw) is decorative only and never touches the robot state feed.
View3D {
    id: view
    property var legAngles: [0, 0, 0, 0]
    property var legHip: [90, 90, 90, 90]
    property var legThigh: [60, 60, 60, 60]
    property var legKnee: [25, 25, 25, 25]
    property real gimbalYaw: 0
    property real gimbalPitch: -5
    property real idleYaw: 0
    property real bodyRoll: 0
    property real bodyPitch: 0
    property real bodyLift: 0
    property real cameraDistance: 1100
    anchors.fill: parent
    environment: SceneEnvironment {
        clearColor: "#0a0e14"
        backgroundMode: SceneEnvironment.Color
        antialiasingMode: SceneEnvironment.MSAA
    }

    PerspectiveCamera {
        id: camera
        position: Qt.vector3d(0, view.cameraDistance * 0.515, view.cameraDistance)
        eulerRotation.x: -24
    }
    DirectionalLight { eulerRotation.x: -50; eulerRotation.y: 35; brightness: 1.6 }
    DirectionalLight {
        eulerRotation.x: -120
        eulerRotation.y: -40
        brightness: 0.5
        color: "#7aa2ff"
    }

    Node {
        id: robot
        y: view.bodyLift
        eulerRotation.x: view.bodyPitch
        eulerRotation.z: view.bodyRoll

        // body
        Model {
            source: "#Cube"
            y: 150
            scale: Qt.vector3d(1.6, 0.6, 2.0)
            materials: PrincipledMaterial {
                baseColor: "#2563eb"
                metalness: 0.5
                roughness: 0.35
            }
        }
        // front sensor pod
        Model {
            source: "#Cube"
            y: 188
            z: -55
            scale: Qt.vector3d(0.55, 0.32, 0.55)
            materials: PrincipledMaterial {
                baseColor: "#22d3ee"
                metalness: 0.6
                roughness: 0.25
            }
        }

        // servo gimbal: yaw then pitch
        Node {
            id: gimbalYawNode
            y: 196
            eulerRotation.y: view.gimbalYaw + view.idleYaw
            Node {
                id: gimbalPitchNode
                eulerRotation.x: view.gimbalPitch
                Model {
                    source: "#Cube"
                    scale: Qt.vector3d(0.4, 0.28, 0.5)
                    materials: PrincipledMaterial {
                        baseColor: "#1f2937"
                        metalness: 0.7
                        roughness: 0.3
                    }
                }
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(0, 0, -34)
                    eulerRotation.x: 90
                    scale: Qt.vector3d(0.12, 0.1, 0.12)
                    materials: PrincipledMaterial {
                        baseColor: "#0ea5e9"
                        metalness: 0.4
                        roughness: 0.2
                    }
                }
            }
        }

        // four legs: parent yaw points local +X outward; a slanted femur reaches
        // the knee, a vertical shin lands the padded foot on y≈0.
        Repeater3D {
            model: 4
            delegate: Node {
                property var conf: [
                    { x: 72, z: 88, yaw: -50.7 },
                    { x: 72, z: -88, yaw: 50.7 },
                    { x: -72, z: 88, yaw: -129.3 },
                    { x: -72, z: -88, yaw: 129.3 }
                ]
                position: Qt.vector3d(conf[index].x, 120, conf[index].z)
                eulerRotation.y: conf[index].yaw + (view.legHip[index] - 90)
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(22.5, -25, 0)
                    scale: Qt.vector3d(0.11, 0.673, 0.11)
                    eulerRotation.z: -138 + view.legThigh[index]
                    materials: PrincipledMaterial {
                        baseColor: "#9aa7b4"
                        metalness: 0.7
                        roughness: 0.4
                    }
                }
                Model {
                    source: "#Cylinder"
                    position: Qt.vector3d(45, -82, 0)
                    scale: Qt.vector3d(0.10, 0.64, 0.10)
                    eulerRotation.z: view.legKnee[index]
                    materials: PrincipledMaterial {
                        baseColor: "#64748b"
                        metalness: 0.7
                        roughness: 0.45
                    }
                }
                Model {
                    source: "#Sphere"
                    position: Qt.vector3d(45, -114, 0)
                    scale: Qt.vector3d(0.12, 0.12, 0.12)
                    materials: PrincipledMaterial {
                        baseColor: "#0f172a"
                        roughness: 0.9
                    }
                }
            }
        }
    }

    // floor at y=0 with a visible grid
    Model {
        source: "#Rectangle"
        y: 0
        scale: Qt.vector3d(40, 40, 1)
        eulerRotation.x: -90
        materials: PrincipledMaterial {
            baseColor: "#1f2937"
            roughness: 0.95
        }
    }
    Node {
        y: 1
        Repeater3D {
            model: 21
            delegate: Model {
                source: "#Cube"
                position: Qt.vector3d(0, 0, (index - 10) * 200)
                scale: Qt.vector3d(40, 0.02, 0.02)
                materials: PrincipledMaterial { baseColor: "#334155"; roughness: 1.0 }
            }
        }
        Repeater3D {
            model: 21
            delegate: Model {
                source: "#Cube"
                position: Qt.vector3d((index - 10) * 200, 0, 0)
                scale: Qt.vector3d(0.02, 0.02, 40)
                materials: PrincipledMaterial { baseColor: "#334155"; roughness: 1.0 }
            }
        }
    }

    OrbitCameraController {
        anchors.fill: parent
        camera: camera
        origin: robot
    }

    NumberAnimation on idleYaw {
        from: -35
        to: 35
        duration: 5000
        loops: Animation.Infinite
        running: true
        easing.type: Easing.InOutSine
    }
}