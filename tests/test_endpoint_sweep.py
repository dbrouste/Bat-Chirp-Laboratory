import copy
import json
from pathlib import Path

import numpy as np
import pytest

from laboratory import endpoint_sweep as sweep
from laboratory.chirp_scores import build_exchange


def prepared():
    t = np.arange(12)*.001
    f = np.array([70000.,75000.,80000.])
    curve = np.column_stack([t,np.full(12,75000.),np.ones(12)])
    kwargs = dict(times_s=t,freqs_hz=f,
        evidence=np.tile([.1,.2,.4,.5,1,.8,.7,.6,.3,.1,.9,.9],(3,1)),
        snr_db=np.tile([5.,5,5,20,20,20,20,20,20,20,20,20],(3,1)),
        anchor_time_s=.004,min_points=3,min_duration_s=0.)
    ref = dict(wav_id="w",wav_path="a.wav",manual_id="m",session_id="s",
               partition="development",manual_points=[[3,75],[7,75]])
    slot = dict(auto_id="a",baseline=curve[3:8].copy(),baseline_error=None,
                probe=dict(curve=curve,kwargs=kwargs),probe_reason=None)
    return dict(references=[ref],slots={"m":slot},candidates=1)


def test_full_crossed_grid_is_deterministic():
    configs=sweep.configurations()
    assert len(configs)==290
    assert configs==sweep.configurations(reversed(sweep.LEFT_GRID),reversed(sweep.RIGHT_GRID))
    assert len({c['configuration_id'] for c in configs})==290
    with pytest.raises(ValueError):sweep.configurations([], [10])


def test_replay_cache_round_trip_and_checksum(tmp_path):
    p=prepared();key="a"*64
    sweep.save_cache(tmp_path,key,p)
    cached=sweep.load_cache(tmp_path,key)
    sweep.assert_same_preparation(p,cached)
    for config in sweep.configurations():
        assert sweep.replay(p,config)==sweep.replay(cached,config)
    target=tmp_path/f'{key}.npz';target.write_bytes(target.read_bytes()+b'corrupt')
    assert sweep.load_cache(tmp_path,key) is None


def test_cache_key_invalidates_audio_reference_version_and_code(tmp_path):
    wav=tmp_path/'x.wav';wav.write_bytes(b'first')
    refs=prepared()['references'];a=sweep.cache_key(wav,refs,'version1')
    assert a==sweep.cache_key(wav,refs,'version1')
    assert a!=sweep.cache_key(wav,refs,'version2')
    changed=copy.deepcopy(refs);changed[0]['manual_points'][0][0]=2
    assert a!=sweep.cache_key(wav,changed,'version1')
    wav.write_bytes(b'second');assert a!=sweep.cache_key(wav,refs,'version1')


def test_losses_and_missing_values_cannot_win_by_disappearing():
    p=prepared();configs=sweep.configurations([10,24],[50])
    data=dict(source={},references=p['references'],configurations=configs,
              associations=[r for c in configs for r in sweep.replay(p,c)])
    rows,_=build_exchange(data);summary=sweep.summarize(rows)
    assert summary['L24_R50']['lost_matches']==1
    assert not summary['L24_R50']['eligible']
    assert summary['L24_R50']['start']['mean'] is None
    assert sweep.shortlist(summary)['best_start']=='L10_R50'
    p['slots']={}
    assert sweep.replay(p,configs[1])[0]['match_status']=='unmatched'
    assert 'auto_points' not in sweep.replay(p,configs[1])[0]


def test_runs_are_reproducible_and_cache_is_verified(tmp_path,monkeypatch):
    p=prepared();root=tmp_path/'wav';root.mkdir();(root/'a.wav').write_bytes(b'audio')
    calls=[]
    def prepare(*args):calls.append(1);return copy.deepcopy(p)
    monkeypatch.setattr(sweep,'prepare_wave',prepare)
    monkeypatch.setattr(sweep,'code_fingerprint',lambda root:'fixed')
    data=dict(source={'frozen_manifest':'synthetic'},references=p['references'])
    out=tmp_path/'out'
    sweep.run(data,root,out,tmp_path,left=[10],right=[50])
    first=(out/'chirp_scores.csv').read_bytes()
    sweep.run(data,root,out,tmp_path,left=[10],right=[50],verify_cache=True)
    assert (out/'chirp_scores.csv').read_bytes()==first
    assert len(calls)==2
    def wrong(*args):
        changed=copy.deepcopy(p);changed['slots']['m']['baseline'][0,1]+=1000;return changed
    monkeypatch.setattr(sweep,'prepare_wave',wrong)
    with pytest.raises(RuntimeError,match='cache/recalculation'):
        sweep.run(data,root,out,tmp_path,left=[10],right=[50],verify_cache=True)


@pytest.mark.parametrize('partition',['validation','test','synthetic',None])
def test_non_development_is_rejected_before_audio_access(tmp_path,partition):
    refs=prepared()['references'];refs[0]['partition']=partition
    with pytest.raises(ValueError,match='only explicitly frozen development'):
        sweep.run(dict(source={},references=refs),tmp_path/'missing',tmp_path/'out',tmp_path)


def test_explicit_negatives_and_partial_annotation_are_distinct(tmp_path,monkeypatch):
    p=prepared();root=tmp_path/'wav';root.mkdir()
    (root/'a.wav').write_bytes(b'positive');(root/'negative.wav').write_bytes(b'negative')
    def prepare(wav,refs):
        value=copy.deepcopy(p)
        if not refs:value['references']=[]
        return value
    monkeypatch.setattr(sweep,'prepare_wave',prepare)
    monkeypatch.setattr(sweep,'code_fingerprint',lambda root:'fixed')
    data=dict(source={},references=p['references'],negatives=[dict(wav_id='n',
        wav_path='negative.wav',session_id='s2',partition='development',review_status='no_chirp')])
    result=sweep.run(data,root,tmp_path/'out',tmp_path,left=[10,24],right=[50])
    assert result['negative_wav_count']==1
    assert result['configurations']['baseline']['negative_false_tracks']==1
    assert result['configurations']['L24_R50']['negative_false_tracks']==0
    data['negatives'][0]['review_status']='partial'
    with pytest.raises(ValueError,match='no_chirp'):
        sweep.run(data,root,tmp_path/'out',tmp_path)


def test_capture_and_cached_replay_match_direct_dsp_on_synthetic_audio(tmp_path):
    import soundfile as sf
    from bat_analysis.reassignment_tracking import track_reassigned_candidate
    from bat_analysis.asymmetric_endpoints import refine_asymmetric_endpoints
    import benchmark.reassignment_detector_seeds as evaluator
    rate=384000;t=np.arange(int(.025*rate))/rate
    y=np.random.default_rng(42).normal(0,1e-5,len(t))
    active=(t>=.005)&(t<=.013);u=t[active]-.005
    y[active]+=.6*np.sin(2*np.pi*(95000*u-.5*(35000/.008)*u*u))*np.sin(np.pi*u/.008)**2
    inputs=tmp_path/'inputs';inputs.mkdir()
    wav=inputs/'a.wav';sf.write(wav,y,rate,subtype='FLOAT')
    ref=dict(wav_id='w',wav_path='a.wav',manual_id='m',session_id='s',partition='development',
             manual_points=[[5.5,92.8],[9,77.5],[12.5,62.2]])
    original=evaluator.track_reassigned_candidate
    p=sweep.prepare_wave(wav,[ref])
    assert evaluator.track_reassigned_candidate is original
    assert p['slots'] and p['slots']['m']['probe']
    probe=p['slots']['m']['probe'];base=p['slots']['m']['baseline'].copy()
    sweep.save_cache(tmp_path/'cache','synthetic',p)
    cached=sweep.load_cache(tmp_path/'cache','synthetic')
    configs=sweep.configurations([8,12,24],[10,50,90])
    for config in configs:
        assert sweep.replay(p,config)==sweep.replay(cached,config)
    # Capture direct calls for all three threshold pairs on the same detector seed.
    candidates=evaluator.detect_candidates_snr_blobs(y,rate,slope_filter_mode='adaptive_v4')
    index=int(p['slots']['m']['auto_id'].split('-')[-1])
    # Read back exactly the FLOAT waveform used by the evaluator.
    audio,_=sf.read(wav)
    for left,right in [(8,10),(12,50),(24,90)]:
        direct=track_reassigned_candidate(audio,rate,candidates[index],
            n_fft=None,hop=None,use_broad_seed=True,complete_ends=True,trim_echo_rebound=True,
            experimental_endpoints=True,experimental_left_snr_db=left,experimental_right_evidence_pct=right)
        replayed,_=refine_asymmetric_endpoints(probe['curve'],**probe['kwargs'],left_snr_db=left,
                                              right_evidence_pct=right)
        assert (direct is None)==(replayed is None)
        if direct is not None:np.testing.assert_array_equal(direct,replayed)
    np.testing.assert_array_equal(p['slots']['m']['baseline'],base)
    negative=sweep.prepare_wave(wav,[])
    assert not negative['references']
    assert len(negative['slots'])==negative['candidates']
    counts=sweep.negative_counts(negative,configs)
    assert counts['baseline']['false_tracks']>=1
    summary=sweep.run(dict(source={'dataset':'synthetic'},references=[ref]),inputs,
        tmp_path/'export',Path(evaluator.__file__).resolve().parents[1])
    assert summary['configuration_count']==290
    assert summary['reference_count']==1
    metadata=json.loads((tmp_path/'export'/'chirp_trajectories.json').read_text())
    assert len(metadata['trajectories'])==290
