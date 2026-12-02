"""Lazy adapters. Never pass reference text or hotwords from the answer to ASR."""
import os,re,threading,wave
from dataclasses import dataclass
from pathlib import Path
DEFAULTS={'whisper':'small','openai_whisper':'small','sensevoice':'iic/SenseVoiceSmall','paraformer':'paraformer-zh'}
@dataclass(frozen=True)
class ASRConfig:
    backend:str='whisper'
    model:str='small'
    device:str='cpu'
    compute_type:str='int8'
    revision:str='master'
    @classmethod
    def environment(cls,model=None):
        b=os.getenv('ASR_BACKEND','whisper')
        if b not in DEFAULTS: raise ValueError('Unsupported ASR_BACKEND')
        return cls(b,model or os.getenv('ASR_MODEL') or (os.getenv('WHISPER_MODEL','small') if b=='whisper' else DEFAULTS[b]),os.getenv('ASR_DEVICE','cpu'),os.getenv('ASR_COMPUTE_TYPE','int8'),os.getenv('ASR_REVISION','master'))
class Recognizer:
    def __init__(self,cfg):
        self.config=cfg
        if cfg.backend=='whisper':
            from faster_whisper import WhisperModel
            self.model=WhisperModel(cfg.model,device=cfg.device,compute_type=cfg.compute_type)
        elif cfg.backend=='openai_whisper':
            import torch
            import whisper
            checkpoint=Path(os.getenv('OPENAI_WHISPER_MODEL_PATH') or Path.home()/'.cache'/'whisper'/f'{cfg.model}.pt').expanduser()
            if not checkpoint.is_file():
                raise FileNotFoundError('Local OpenAI Whisper checkpoint missing; configure OPENAI_WHISPER_MODEL_PATH')
            threads=int(os.getenv('ASR_CPU_THREADS','4'))
            if not 1<=threads<=32:
                raise ValueError('ASR_CPU_THREADS must be between 1 and 32')
            if cfg.device=='cpu':
                torch.set_num_threads(threads)
            # A local checkpoint path avoids an implicit network download. Keep
            # cfg.model as the public model name, not the private filesystem path.
            self.model=whisper.load_model(str(checkpoint),device=cfg.device)
            # Decoding and word alignment install temporary hooks on this model.
            # Both entry points must finish their full inference before reuse.
            self._inference_lock=threading.Lock()
        elif cfg.backend in ('sensevoice','paraformer'):
            from funasr import AutoModel
            self.model=AutoModel(model=cfg.model,model_revision=cfg.revision,device=cfg.device,disable_update=True,trust_remote_code=False)
        else: raise ValueError('Unsupported backend')
    def _samples(self,path):
        import numpy as np
        with wave.open(str(path),'rb') as w:
            if (w.getframerate(),w.getnchannels(),w.getsampwidth())!=(16000,1,2):raise ValueError('Expected 16k mono PCM16')
            return np.frombuffer(w.readframes(w.getnframes()),dtype=np.int16).astype(np.float32)/32768.
    def transcribe(self,path):
        if self.config.backend=='whisper':
            seg,_=self.model.transcribe(self._samples(path),language='zh',beam_size=5,temperature=0,condition_on_previous_text=False,vad_filter=False)
            return ''.join(s.text for s in seg).strip()
        if self.config.backend=='openai_whisper':
            return self._openai_result(path,word_timestamps=False)['text'].strip()
        kw={'language':'zh','use_itn':False} if self.config.backend=='sensevoice' else {}
        res=self.model.generate(input=self._samples(path),cache={},fs=16000,**kw)
        if not isinstance(res,list) or not res or any('text' not in r for r in res): raise RuntimeError('Invalid ASR response')
        return re.sub(r'<\|[^|]*\|>','',''.join(r['text'] for r in res)).strip()
    def transcribe_with_words(self,path):
        """返回 (text, words)；words 为 [{'text','start','end'}]，不支持的模型返回 None。

        只用于声调证据定位，不改变原有转写结果。
        """
        if self.config.backend=='openai_whisper':
            result=self._openai_result(path,word_timestamps=True)
            words=[{'text':word['word'],'start':float(word['start']),'end':float(word['end'])}
                   for segment in result.get('segments',[]) for word in segment.get('words',[])]
            return result['text'].strip(),words
        if self.config.backend!='whisper':
            return self.transcribe(path),None
        seg,_=self.model.transcribe(self._samples(path),language='zh',beam_size=5,temperature=0,condition_on_previous_text=False,vad_filter=False,word_timestamps=True)
        text=[];words=[]
        for s in seg:
            text.append(s.text)
            for w in (s.words or []):words.append({'text':w.word,'start':float(w.start),'end':float(w.end)})
        return ''.join(text).strip(),words
    def _openai_result(self,path,word_timestamps):
        with self._inference_lock:
            result=self.model.transcribe(self._samples(path),language='zh',beam_size=5,
                temperature=0,condition_on_previous_text=False,fp16=False,
                word_timestamps=word_timestamps,verbose=None)
            if not isinstance(result,dict) or not isinstance(result.get('text'),str):
                raise RuntimeError('Invalid OpenAI Whisper response')
        return result
_LOCK=threading.Lock()
_CACHE={}
def _recognizer(config=None):
    cfg=config or ASRConfig.environment()
    with _LOCK:
        if cfg not in _CACHE: _CACHE[cfg]=Recognizer(cfg)
        return _CACHE[cfg]
def transcribe(path,config=None):
    return _recognizer(config).transcribe(path)
def transcribe_with_words(path,config=None):
    return _recognizer(config).transcribe_with_words(path)
