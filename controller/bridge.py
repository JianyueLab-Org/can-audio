"""C# 客户端的 JSON Lines 语音进程；stdout 仅用于协议，日志写 stderr。

协议见同目录 README.md。PTT 输入、电台栈规则都在 C# 里，这里只管语音。
"""
import json
import logging
import os
from pathlib import Path
import sys
import threading
from connectionstatus import snapshot as connection_snapshot

sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
ROOT = Path(__file__).resolve().parent
os.environ['PATH'] = str(ROOT) + os.pathsep + os.environ.get('PATH', '')
os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
_output = sys.stdout
sys.stdout = sys.stderr
logging.basicConfig(stream=sys.stderr, level=logging.INFO)
_lock = threading.Lock()


def emit(**data):
    with _lock:
        _output.write(json.dumps(data, ensure_ascii=False) + '\n')
        _output.flush()


def main():
    import pyaudio
    from audiodevices import list_devices
    from syncplan import SyncPlan
    from voice import VoiceClient
    from calibration import Calibration
    client = None
    calibration = None
    stop_status = threading.Event()

    def publish_status():
        while not stop_status.wait(1):
            try:
                emit(event='connection', **connection_snapshot(client))
            except Exception:
                logging.exception('Could not read connection status')

    status_thread = threading.Thread(target=publish_status, daemon=True)
    status_thread.start()
    try:
        emit(event='ready')
        for line in sys.stdin:
            request = {}
            try:
                request = json.loads(line)
                command = request['command']
                data = request.get('data') or {}
                result = None
                if command == 'devices':
                    audio = pyaudio.PyAudio()
                    try:
                        result = list_devices(audio)
                    finally:
                        audio.terminate()
                elif command == 'connect':
                    if client:
                        client.disconnect()
                    client = VoiceClient(data['host'], data['cid'], data['password'], port=data['port'],
                        ip_family=data.get('ip_family', 'auto'),
                        on_state=lambda state, message: emit(event='state', state=state, message=message),
                        on_rx=lambda khz, active, callsign: emit(event='rx', khz=khz, active=active, callsign=callsign),
                        on_tx=lambda active: emit(event='tx', active=active),
                        on_line=lambda **line: emit(event='line', **line))
                    client._input_device = data.get('input')
                    client._output_device = data.get('output')
                    result = client.connect()
                elif command == 'sync' and client:
                    plan = SyncPlan.from_dict(data)
                    if not plan.tx_frequencies():
                        client.stop_radio_transmit()
                    # 频道同步会等待网络往返，不能挡住 PTT 松开指令。
                    threading.Thread(target=client.sync, args=(plan,), daemon=True).start()
                elif command == 'line' and client:
                    result = client.line(data['op'], data['id'], cid=data.get('cid'),
                                         kind=data.get('kind', 'cold'), callsign=data.get('callsign', ''))
                elif command == 'range_audio' and client:
                    result = {'entries': client.set_range_audio_policy(request.get('data'))}
                elif command == 'calibrate':
                    # 不需要连着；立即返回，进度和结果走 calibration 事件
                    if calibration:
                        calibration.cancel()
                    calibration = Calibration(data.get('input'), data.get('denoise', True),
                                              lambda event: emit(event='calibration', **event))
                    calibration.start()
                elif command == 'calibrate_cancel':
                    if calibration:
                        calibration.cancel()
                        calibration = None
                elif command == 'audio' and client:
                    client.set_mic_volume(data['mic'])
                    if data.get('baseline') is not None:
                        client.set_mic_baseline(data['baseline'])
                    client.set_speaker_volume(data['speaker'])
                    client.set_mic_denoise(data['denoise'])
                    if data.get('line') is not None:
                        client.set_line_volume(data['line'])
                    client.setup_audio(data.get('input'), data.get('output'))
                elif command == 'ptt':
                    if client:
                        if data['active']:
                            client.start_transmit(data.get('target', 'radio'))
                        else:
                            client.stop_transmit()
                elif command == 'disconnect':
                    if client:
                        client.disconnect()
                        client = None
                elif command == 'quit':
                    break
                else:
                    raise ValueError('未知命令或尚未连接: ' + command)
                emit(id=request['id'], result=result)
            except Exception as error:
                logging.exception('Bridge command failed')
                emit(id=request.get('id'), error=str(error))
    finally:
        stop_status.set()
        status_thread.join(timeout=2)
        if calibration:
            calibration.cancel()
        if client:
            client.disconnect()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        emit(event='fatal', message=str(error))
        raise
