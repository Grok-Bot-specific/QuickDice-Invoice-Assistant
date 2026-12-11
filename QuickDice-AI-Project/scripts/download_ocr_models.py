"""Explicit, opt-in model download. Never imported by the application."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accept-download', action='store_true', required=True)
    parser.parse_args()
    import rapidocr
    import yaml
    manifest = yaml.safe_load((Path(rapidocr.__file__).parent / 'default_models.yaml').read_text('utf-8'))
    entries = []
    for name in ('eng', 'ara', 'osd'):
        entries.append(dict(path=f'tessdata/{name}.traineddata', url=f'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/{name}.traineddata', license='Apache-2.0', upstream='tesseract-ocr/tessdata_fast'))
    for task, name in [('det', 'ch_PP-OCRv5_det_mobile'), ('rec', 'en_PP-OCRv5_rec_mobile'), ('rec', 'arabic_PP-OCRv5_rec_mobile')]:
        item = manifest['onnxruntime']['PP-OCRv5'][task][name]
        entries.append(dict(path=f'rapid/{name}.onnx', url=item['model_dir'], expected_sha256=item['SHA256'], license='Apache-2.0 (PaddleOCR upstream; RapidAI ONNX conversion)', upstream='PaddlePaddle/PaddleOCR -> RapidAI/RapidOCR v3.10.0'))
    entries.append(dict(path='LICENSE-tessdata.txt', url='https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/LICENSE', license='Apache-2.0'))
    entries.append(dict(path='LICENSE-PaddleOCR.txt', url='https://raw.githubusercontent.com/PaddlePaddle/PaddleOCR/main/LICENSE', license='Apache-2.0'))
    entries.append(dict(path='LICENSE-RapidOCR.txt', url='https://raw.githubusercontent.com/RapidAI/RapidOCR/main/LICENSE', license='Apache-2.0'))
    root = ROOT / 'models'
    root.mkdir(exist_ok=True)
    for item in entries:
        path = root / item['path']
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            print('Downloading', item['url'], flush=True)
            temp = path.with_suffix(path.suffix + '.partial')
            with urllib.request.urlopen(item['url'], timeout=90) as response, temp.open('wb') as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    if output.tell() > 40 * 1024 * 1024:
                        raise RuntimeError('Unexpectedly large model; stopped at 40 MiB')
            digest = hashlib.sha256(temp.read_bytes()).hexdigest()
            if item.get('expected_sha256', digest) != digest:
                raise RuntimeError(f'Publisher hash mismatch: {path}')
            temp.replace(path)
        item.update(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        if item.get('expected_sha256', item['sha256']) != item['sha256']:
            raise RuntimeError(f'Existing model hash mismatch: {path}')
        print(item['path'], item['bytes'], item['sha256'], flush=True)
    (root / 'manifest.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
