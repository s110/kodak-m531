// Señales de orientación de una imagen, sacadas con Vision (macOS, todo local: nada sale de la máquina).
//
// uso:  m531-vision [--huella] [--lado N] IMAGEN...        una línea JSON por imagen, en el mismo orden
//
// No decide nada: mira la imagen en sus cuatro posiciones (etiqueta Orientation 1, 6, 3 y 8 aplicada a
// los píxeles tal como están guardados; la etiqueta que traiga el archivo se ignora) y anota lo que Vision
// encuentra en cada una. La decisión la toma tools/orientacion.py, que es lo que se prueba.
//
// Por posición ("o" = etiqueta con la que se miró):
//   caras    [{c, area, ang, calidad, guinada}]  c = confianza; ang = grados entre "arriba del cuadro" y
//            la dirección boca → ojos (0 = cara derecha en esa posición); area = fracción del cuadro
//   cuerpos  [{c, ang}]      ang = dirección cadera → cuello, igual convención
//   animales [{c, ang, tipo}] ang = dirección cuello → cabeza/nariz del animal (null si no hay pose)
//   texto    [{c, letras, ang}]  una por línea leída; ang = dirección pie → cabeza de las letras
//   huella   [float]         sólo con --huella: vector de VNGenerateImageFeaturePrintRequest
import Foundation
import Vision
import ImageIO
import CoreGraphics

func cargar(_ ruta: String, lado: Int) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: ruta) as CFURL, nil) else { return nil }
    let op: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: false,     // los píxeles como están guardados
        kCGImageSourceThumbnailMaxPixelSize: lado,
    ]
    return CGImageSourceCreateThumbnailAtIndex(src, 0, op as CFDictionary)
}

func centro(_ r: VNFaceLandmarkRegion2D?, _ tam: CGSize) -> CGPoint? {
    guard let r = r, r.pointCount > 0 else { return nil }
    let ps = r.pointsInImage(imageSize: tam)
    var x: CGFloat = 0, y: CGFloat = 0
    for p in ps { x += p.x; y += p.y }
    return CGPoint(x: x / CGFloat(ps.count), y: y / CGFloat(ps.count))
}

/// Grados entre "arriba" y el vector a → b, en coordenadas de Vision (origen abajo a la izquierda).
/// Positivo = inclinado hacia la derecha del cuadro.
func angulo(_ a: CGPoint, _ b: CGPoint) -> Double {
    return Double(atan2(b.x - a.x, b.y - a.y)) * 180 / Double.pi
}

func r3(_ v: Double) -> Double { return (v * 1000).rounded() / 1000 }

func mirar(_ img: CGImage, _ o: CGImagePropertyOrientation, huella: Bool) -> [String: Any] {
    let girada = o == .right || o == .left
    let tam = CGSize(width: girada ? img.height : img.width, height: girada ? img.width : img.height)
    let h = VNImageRequestHandler(cgImage: img, orientation: o, options: [:])
    let rCaras = VNDetectFaceLandmarksRequest()
    let rCalidad = VNDetectFaceCaptureQualityRequest()
    let rCuerpos = VNDetectHumanBodyPoseRequest()
    let rTexto = VNRecognizeTextRequest()
    rTexto.recognitionLevel = .accurate
    rTexto.usesLanguageCorrection = false
    let rAnimales = VNRecognizeAnimalsRequest()
    let rPoseAnimal = VNDetectAnimalBodyPoseRequest()
    let rHuella = VNGenerateImageFeaturePrintRequest()
    // Revisión fija (si macOS trae otra por omisión el vector no sería el del entrenamiento) y recorte
    // cuadrado centrado: el vector no puede saber si el archivo es apaisado o vertical, sólo qué hay.
    rHuella.revision = VNGenerateImageFeaturePrintRequestRevision2
    rHuella.imageCropAndScaleOption = .centerCrop
    var pedidos: [VNRequest] = [rCaras, rCalidad, rCuerpos, rTexto, rAnimales, rPoseAnimal]
    if huella { pedidos.append(rHuella) }
    var salida: [String: Any] = ["o": Int(o.rawValue)]
    // cada pedido por separado: si uno falla (modelo no disponible) los demás siguen
    var fallos: [String] = []
    for p in pedidos {
        do { try h.perform([p]) } catch { fallos.append(String(describing: type(of: p))) }
    }
    if !fallos.isEmpty { salida["fallos"] = fallos }

    var calidades: [(CGRect, Double)] = []
    for f in rCalidad.results ?? [] {
        if let q = f.faceCaptureQuality { calidades.append((f.boundingBox, Double(q))) }
    }
    var caras: [[String: Any]] = []
    for f in rCaras.results ?? [] {
        var d: [String: Any] = ["c": r3(Double(f.confidence)), "area": r3(Double(f.boundingBox.width * f.boundingBox.height))]
        if let lm = f.landmarks {
            let oi = centro(lm.leftEye, tam), od = centro(lm.rightEye, tam)
            let boca = centro(lm.outerLips, tam) ?? centro(lm.innerLips, tam)
            if let oi = oi, let od = od, let boca = boca {
                let ojos = CGPoint(x: (oi.x + od.x) / 2, y: (oi.y + od.y) / 2)
                d["ang"] = r3(angulo(boca, ojos))
            }
        }
        if d["ang"] == nil, let roll = f.roll { d["ang"] = r3(-roll.doubleValue * 180 / Double.pi); d["sin_puntos"] = true }
        if let y = f.yaw { d["guinada"] = r3(y.doubleValue * 180 / Double.pi) }
        var mejor = 0.0, q: Double? = nil
        for (caja, v) in calidades {
            let i = caja.intersection(f.boundingBox)
            let a = i.isNull ? 0 : Double(i.width * i.height)
            if a > mejor { mejor = a; q = v }
        }
        if let q = q { d["calidad"] = r3(q) }
        caras.append(d)
    }
    salida["caras"] = caras

    var cuerpos: [[String: Any]] = []
    for b in rCuerpos.results ?? [] {
        guard let cuello = try? b.recognizedPoint(.neck), let raiz = try? b.recognizedPoint(.root) else { continue }
        if cuello.confidence < 0.3 || raiz.confidence < 0.3 { continue }
        let a = CGPoint(x: raiz.location.x * tam.width, y: raiz.location.y * tam.height)
        let c = CGPoint(x: cuello.location.x * tam.width, y: cuello.location.y * tam.height)
        let largo = hypot(c.x - a.x, c.y - a.y) / max(tam.width, tam.height)
        cuerpos.append(["c": r3(Double(min(cuello.confidence, raiz.confidence))), "ang": r3(angulo(a, c)), "largo": r3(Double(largo))])
    }
    salida["cuerpos"] = cuerpos

    var animales: [[String: Any]] = []
    let poses = rPoseAnimal.results ?? []
    for a in rAnimales.results ?? [] {
        var d: [String: Any] = ["c": r3(Double(a.confidence)), "tipo": a.labels.first?.identifier ?? "?",
                                "area": r3(Double(a.boundingBox.width * a.boundingBox.height))]
        for p in poses {
            guard let cuello = try? p.recognizedPoint(.neck), let nariz = try? p.recognizedPoint(.nose) else { continue }
            let oi = try? p.recognizedPoint(.leftEye), od = try? p.recognizedPoint(.rightEye)
            if cuello.confidence < 0.3 { continue }
            let base = CGPoint(x: cuello.location.x * tam.width, y: cuello.location.y * tam.height)
            var cab: CGPoint? = nil
            if let oi = oi, let od = od, oi.confidence > 0.3, od.confidence > 0.3 {
                cab = CGPoint(x: (oi.location.x + od.location.x) / 2 * tam.width, y: (oi.location.y + od.location.y) / 2 * tam.height)
            } else if nariz.confidence > 0.3 {
                cab = CGPoint(x: nariz.location.x * tam.width, y: nariz.location.y * tam.height)
            }
            if let cab = cab, a.boundingBox.insetBy(dx: -0.05, dy: -0.05).contains(cuello.location) {
                d["ang"] = r3(angulo(base, cab))
            }
        }
        animales.append(d)
    }
    salida["animales"] = animales

    // Vision lee el texto en cualquier posición y da el cuadro de cada línea en el sentido de lectura:
    // la dirección "abajo → arriba" de la línea dice hacia dónde está su parte de arriba.
    var texto: [[String: Any]] = []
    for t in rTexto.results ?? [] {
        guard let c = t.topCandidates(1).first else { continue }
        let letras = c.string.filter { $0.isLetter || $0.isNumber }.count
        if letras < 3 { continue }
        let abajo = CGPoint(x: (t.bottomLeft.x + t.bottomRight.x) / 2 * tam.width, y: (t.bottomLeft.y + t.bottomRight.y) / 2 * tam.height)
        let arriba = CGPoint(x: (t.topLeft.x + t.topRight.x) / 2 * tam.width, y: (t.topLeft.y + t.topRight.y) / 2 * tam.height)
        texto.append(["c": r3(Double(c.confidence)), "letras": letras, "ang": r3(angulo(abajo, arriba))])
    }
    salida["texto"] = texto

    if huella, let fp = rHuella.results?.first {
        var v = [Float](repeating: 0, count: fp.elementCount)
        try? fp.copy(to: &v)
        salida["huella"] = v.map { Double((($0 * 10000).rounded()) / 10000) }
        salida["huella_rev"] = rHuella.revision
    }
    return salida
}

extension VNFeaturePrintObservation {
    func copy(to v: inout [Float]) throws {
        data.withUnsafeBytes { p in
            if elementType == .float {
                let f = p.bindMemory(to: Float.self)
                for i in 0..<min(v.count, f.count) { v[i] = f[i] }
            } else {
                let f = p.bindMemory(to: Double.self)
                for i in 0..<min(v.count, f.count) { v[i] = Float(f[i]) }
            }
        }
    }
}

var args = Array(CommandLine.arguments.dropFirst())
var huella = false
var lado = 2048
var rutas: [String] = []
var i = 0
while i < args.count {
    if args[i] == "--huella" { huella = true }
    else if args[i] == "--lado", i + 1 < args.count { lado = Int(args[i + 1]) ?? lado; i += 1 }
    else { rutas.append(args[i]) }
    i += 1
}
if rutas.isEmpty {
    FileHandle.standardError.write("uso: m531-vision [--huella] [--lado N] IMAGEN...\n".data(using: .utf8)!)
    exit(2)
}
let posiciones: [CGImagePropertyOrientation] = [.up, .right, .down, .left]     // 1, 6, 3, 8
for ruta in rutas {
    var linea: [String: Any] = ["ruta": ruta]
    autoreleasepool {
        if let img = cargar(ruta, lado: lado) {
            linea["ancho"] = img.width
            linea["alto"] = img.height
            linea["posiciones"] = posiciones.map { mirar(img, $0, huella: huella) }
        } else {
            linea["error"] = "no se pudo abrir"
        }
    }
    let datos = try! JSONSerialization.data(withJSONObject: linea, options: [.sortedKeys])
    FileHandle.standardOutput.write(datos)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}
