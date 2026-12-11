"""Local providers. Explicit model paths + verified manifest; no automatic downloads."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
from .schema import Token

DEFAULT_MODELS = Path(__file__).resolve().parents[3] / 'models'


def verify_models(root, names):
    manifest = json.loads((root/'manifest.json').read_text('utf-8'))
    by_path = {m['path']: m for m in manifest}
    digests = []
    for name in names:
        entry = by_path[name]
        digest = hashlib.sha256((root/name).read_bytes()).hexdigest()
        if digest != entry['sha256']:
            raise RuntimeError(f'OCR 模型哈希不一致：{name}')
        digests.append(digest)
    return hashlib.sha256(''.join(digests).encode()).hexdigest()[:20]


class TesseractProvider:
    name = 'tesseract-eng-ara'

    def __init__(self, root=DEFAULT_MODELS):
        from tesserocr import PyTessBaseAPI, OEM, PSM
        self.root = Path(root)
        self.fingerprint = self.name + '-' + importlib.metadata.version('tesserocr') + '-' + verify_models(self.root, ['tessdata/eng.traineddata','tessdata/ara.traineddata','tessdata/osd.traineddata'])
        self.api = PyTessBaseAPI(path=str(self.root/'tessdata'), lang='eng+ara', oem=OEM.LSTM_ONLY, psm=PSM.AUTO)

    def recognize(self, image, page):
        from tesserocr import RIL
        self.api.SetImage(image)
        self.api.Recognize()
        iterator = self.api.GetIterator()
        tokens = []
        if iterator:
            while True:
                text = iterator.GetUTF8Text(RIL.WORD)
                box = iterator.BoundingBox(RIL.WORD)
                if text and box:
                    tokens.append(Token(text.strip(), [box[0]/image.width,box[1]/image.height,box[2]/image.width,box[3]/image.height], iterator.Confidence(RIL.WORD)/100, self.name, page))
                if not iterator.Next(RIL.WORD):
                    break
        return tokens

    def orientation(self, image):
        from tesserocr import PyTessBaseAPI, PSM
        with PyTessBaseAPI(path=str(self.root/'tessdata'), lang='osd', psm=PSM.OSD_ONLY) as api:
            api.SetImage(image)
            return api.DetectOrientationScript()


class RapidProvider:
    def __init__(self, language='en', root=DEFAULT_MODELS):
        from rapidocr import RapidOCR
        from rapidocr.utils.typings import OCRVersion, ModelType, LangRec
        root = Path(root)
        self.name = f'rapid-ppv5-{language}'
        det = 'rapid/ch_PP-OCRv5_det_mobile.onnx'
        rec = f'rapid/{language}_PP-OCRv5_rec_mobile.onnx'
        self.fingerprint = self.name + '-' + importlib.metadata.version('rapidocr') + '-' + verify_models(root, [det,rec])
        # Every active weight is an explicit local file. No implicit downloader.
        self.engine = RapidOCR(params={
            'Global.use_cls': False, 'Global.max_side_len': 3500, 'Global.text_score': .35,
            'Global.log_level': 'warning', 'Det.ocr_version':OCRVersion.PPOCRV5, 'Det.model_type':ModelType.MOBILE,
            'Det.model_path':str(root/det), 'Det.limit_side_len':1600, 'Det.limit_type':'max',
            'Rec.ocr_version':OCRVersion.PPOCRV5, 'Rec.lang_type':LangRec(language), 'Rec.model_type':ModelType.MOBILE,
            'Rec.model_path':str(root/rec), 'EngineConfig.onnxruntime.intra_op_num_threads':2,
            'EngineConfig.onnxruntime.inter_op_num_threads':1})

    def recognize(self, image, page):
        import numpy as np
        result = self.engine(np.array(image)[:,:,::-1].copy(), use_cls=False)
        if result.boxes is None:
            return []
        return [Token(text, [float(box[:,0].min()/image.width),float(box[:,1].min()/image.height),float(box[:,0].max()/image.width),float(box[:,1].max()/image.height)],float(score),self.name,page)
                for box,text,score in zip(result.boxes,result.txts,result.scores)]


def create_provider(name, root=DEFAULT_MODELS):
    if name == 'tesseract':
        return TesseractProvider(root)
    if name in ('rapid-en','rapid-arabic'):
        return RapidProvider(name.removeprefix('rapid-'),root)
    raise ValueError('Unknown local OCR provider: '+name)
