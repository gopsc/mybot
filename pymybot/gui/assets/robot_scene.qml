import QtQuick
import QtQuick3D
import QtQuick3D.Helpers

// P1 static robot scene: primitives only, camera orbit + slow auto-spin.
View3D {
    id: view
    anchors.fill: parent
    environment: SceneEnvironment {
        clearColor: "#0a0e14"
        backgroundMode: SceneEnvironment.Color
        antialiasingMode: SceneEnvironment.MSAA
    }

    PerspectiveCamera {
        id: camera
        position: Qt.vector3d(0, 260, 480)
        eulerRotation.x: -22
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
        y: 70
        property real spin: -20
        eulerRotation.y: spin
        NumberAnimation on spin {
            from: -20
            to: 340
            duration: 16000
            loops: Animation.Infinite
            running: true
        }

        // body
        Model {
            source: "#Cube"
            scale: Qt.vector3d(1.8, 0.7, 2.4)
            materials: PrincipledMaterial {
                baseColor: "#2563eb"
                metalness: 0.5
                roughness: 0.35
            }
        }
        // head / sensor pod
        Model {
            source: "#Cube"
            position: Qt.vector3d(0, 45, -160)
            scale: Qt.vector3d(0.8, 0.8, 0.8)
            materials: PrincipledMaterial {
                baseColor: "#22d3ee"
                metalness: 0.6
                roughness: 0.25
            }
        }
        // legs
        Repeater3D {
            model: 8
            delegate: Model {
                source: "#Cylinder"
                scale: Qt.vector3d(0.16, 0.9, 0.16)
                position: Qt.vector3d((index % 2 === 0 ? -1 : 1) * 100,
                                      -70,
                                      -150 + Math.floor(index / 2) * 100)
                eulerRotation.z: (index % 2 === 0 ? 1 : -1) * 20
                materials: PrincipledMaterial {
                    baseColor: "#9aa7b4"
                    metalness: 0.7
                    roughness: 0.4
                }
            }
        }
    }

    // floor
    Model {
        source: "#Rectangle"
        y: -2
        scale: Qt.vector3d(40, 40, 1)
        eulerRotation.x: -90
        materials: PrincipledMaterial {
            baseColor: "#0f172a"
            roughness: 1.0
        }
    }

    OrbitCameraController {
        anchors.fill: parent
        camera: camera
        origin: robot
    }
}
