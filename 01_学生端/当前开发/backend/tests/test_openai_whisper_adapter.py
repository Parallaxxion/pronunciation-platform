"""Mock adapter tests only; these do not measure speech recognition accuracy."""
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.services.asr_backends import ASRConfig,Recognizer


@pytest.fixture
def mocked_backend(monkeypatch,tmp_path):
    checkpoint=tmp_path/'small.pt';checkpoint.write_bytes(b'mock checkpoint')
    calls={}
    def transcribe(samples,**kwargs):
        calls['samples']=samples;calls['transcribe']=kwargs
        return {'text':'  你好。  ','segments':[{'words':[{'word':'你好','start':0.1,'end':0.6}]}]}
    model=SimpleNamespace(transcribe=transcribe)
    def load_model(path,**kwargs):calls['load']=(path,kwargs);return model
    monkeypatch.setitem(sys.modules,'whisper',SimpleNamespace(load_model=load_model))
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(set_num_threads=lambda value:calls.update(threads=value)))
    monkeypatch.setenv('OPENAI_WHISPER_MODEL_PATH',str(checkpoint))
    monkeypatch.setenv('ASR_CPU_THREADS','4')
    monkeypatch.setattr(Recognizer,'_samples',lambda self,path:'mock audio only')
    return checkpoint,calls,model


def test_new_backend_uses_local_checkpoint_and_returns_word_times(mocked_backend):
    checkpoint,calls,_=mocked_backend
    recognizer=Recognizer(ASRConfig(backend='openai_whisper',model='small'))
    text,words=recognizer.transcribe_with_words('mock.wav')
    assert calls['load']==(str(checkpoint),{'device':'cpu'})
    assert calls['threads']==4
    assert text=='你好。'
    assert words==[{'text':'你好','start':0.1,'end':0.6}]
    assert calls['transcribe']==dict(language='zh',beam_size=5,temperature=0,
        condition_on_previous_text=False,fp16=False,word_timestamps=True,verbose=None)
    assert recognizer.config.model=='small'


def test_text_only_does_not_request_word_alignment(mocked_backend):
    _,calls,_=mocked_backend
    assert Recognizer(ASRConfig(backend='openai_whisper')).transcribe('mock.wav')=='你好。'
    assert calls['transcribe']['word_timestamps'] is False
    assert 'initial_prompt' not in calls['transcribe']


def test_missing_checkpoint_never_calls_model_loader(mocked_backend,monkeypatch):
    checkpoint,calls,_=mocked_backend;checkpoint.unlink()
    with pytest.raises(FileNotFoundError,match='Local OpenAI Whisper checkpoint missing'):
        Recognizer(ASRConfig(backend='openai_whisper'))
    assert 'load' not in calls


@pytest.mark.parametrize('value',['0','33','invalid'])
def test_invalid_thread_count_rejected(mocked_backend,monkeypatch,value):
    _,calls,_=mocked_backend;monkeypatch.setenv('ASR_CPU_THREADS',value)
    with pytest.raises(ValueError):Recognizer(ASRConfig(backend='openai_whisper'))
    assert 'load' not in calls


def test_invalid_result_fails_instead_of_claiming_empty_success(mocked_backend):
    _,_,model=mocked_backend;model.transcribe=lambda *a,**k:{'text':None}
    with pytest.raises(RuntimeError,match='Invalid OpenAI Whisper response'):
        Recognizer(ASRConfig(backend='openai_whisper')).transcribe('mock.wav')


def test_backend_environment_keeps_existing_defaults(monkeypatch):
    monkeypatch.setenv('ASR_BACKEND','openai_whisper');monkeypatch.delenv('ASR_MODEL',raising=False)
    assert ASRConfig.environment().model=='small'
    monkeypatch.setenv('ASR_BACKEND','whisper');monkeypatch.setenv('WHISPER_MODEL','base')
    assert ASRConfig.environment().model=='base'


def test_overlapping_text_and_word_requests_share_instance_inference_lock(mocked_backend):
    _,_,model=mocked_backend
    recognizer=Recognizer(ASRConfig(backend='openai_whisper'))
    first_entered=threading.Event()
    second_attempted=threading.Event()
    second_entered=threading.Event()
    release_first=threading.Event()
    state_lock=threading.Lock()
    state={'active':0,'max_active':0,'calls':0}

    def transcribe(samples,**kwargs):
        with state_lock:
            state['calls']+=1
            invocation=state['calls']
            state['active']+=1
            state['max_active']=max(state['max_active'],state['active'])
        try:
            if invocation==1:
                first_entered.set()
                assert release_first.wait(3), 'first inference was not released'
            else:
                second_entered.set()
            return {'text':'你好。','segments':[{'words':[{'word':'你好','start':0.1,'end':0.6}]}]}
        finally:
            with state_lock:
                state['active']-=1

    def request_words():
        second_attempted.set()
        return recognizer.transcribe_with_words('second-mock.wav')

    model.transcribe=transcribe
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(recognizer.transcribe,'first-mock.wav')
        try:
            assert first_entered.wait(2)
            second=executor.submit(request_words)
            assert second_attempted.wait(2)
            assert not second_entered.wait(0.2), 'shared model inference overlapped'
        finally:
            release_first.set()
        assert first.result(timeout=2)=='你好。'
        assert second.result(timeout=2)==('你好。',[{'text':'你好','start':0.1,'end':0.6}])
    assert second_entered.is_set()
    assert state=={'active':0,'max_active':1,'calls':2}
