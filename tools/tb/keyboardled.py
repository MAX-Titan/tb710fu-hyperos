"""Drive the Lenovo keyboard's microphone and volume mute indicators from Android's audio state.

The Lenovo Keyboard Pack (IIC 17ef:6271) exposes only LED_CAPSL through evdev, so AOSP's
KeyboardLedController finds zero standard mic-mute or volume-mute lights. MIUI's MuteLightFeature is
for Xiaomi's own keyboard protocol and does nothing here.

Lenovo's original vendor HAL (vendor.lenovo.hardware.keyboard.IKeyboard/default, already running and
unchanged in this port) implements setKeyboardStatus: status type 2 is the volume mute indicator and
writes command 1 (muted/light on) or 2 (unmuted/light off); status type 3 is the microphone indicator
and writes command 3 or 4. The HAL writes those commands to the kernel's
/sys/devices/platform/soc/soc:lenovo_kb/keyboard_status. The vendor SELinux policy explicitly includes
system_server in hal_lenovokeyboard_client, which allows the binder call from system_server.

This patch adds a small raw-binder bridge and calls it from
KeyboardLedController.updateMicMuteLedState() and updateVolumeMuteLedState(). The microphone method
already runs when microphone mute or sensor privacy changes. For volume mute, AudioService publishes
STREAM_MUTE_CHANGED_ACTION with the real stream type (STREAM_MUSIC=3), while the receiver in
KeyboardLedController only accepts USE_DEFAULT_STREAM_TYPE and therefore never refreshes. The patch
makes the receiver accept STREAM_MUSIC and makes updateVolumeMuteLedState() query STREAM_MUSIC
explicitly instead of the active-stream sentinel, so an active-stream change cannot leave the LED
stale. systemRunning() enqueues the existing update messages (what=2 for microphone, what=3 for
volume) on mHandler rather than calling the HAL on the system_server main thread;
onInputDeviceChanged() already runs on that handler. Both paths resynchronize the hardware LEDs at
boot and on every input-device change. This is separate from, and does not replace, the framework-res
overlay which makes KEYCODE_MUTE toggle the microphone privacy state (#171/#185).
"""
import hashlib, os, re, shutil, tempfile, zipfile

from . import miuicamera
from .sources import SourceError

CLASS = 'com/android/server/input/KeyboardLedController.smali'
HELPER = 'com/android/server/input/LenovoKeyboardMicLed.smali'
RECEIVER_CLASS = 'KeyboardLedController$2.smali'
MARK = 'TB710FU-MicLed'
HELPER_CLASS = 'Lcom/android/server/input/LenovoKeyboardMicLed;'
HELPER_CALL = f'invoke-static {{v2}}, {HELPER_CLASS}->setMicrophoneMuted(Z)V'
VOLUME_HELPER_CALL = f'invoke-static {{v0}}, {HELPER_CLASS}->setVolumeMuted(Z)V'

HELPER_SMALI = r'''.class public final Lcom/android/server/input/LenovoKeyboardMicLed;
.super Ljava/lang/Object;
.source "LenovoKeyboardMicLed.java"


# direct methods
.method public constructor <init>()V
    .locals 0

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V

    return-void
.end method

.method public static setMicrophoneMuted(Z)V
    .locals 1

    const/4 v0, 0x3

    invoke-static {v0, p0}, Lcom/android/server/input/LenovoKeyboardMicLed;->setMuteLed(IZ)V

    return-void
.end method

.method public static setVolumeMuted(Z)V
    .locals 1

    const/4 v0, 0x2

    invoke-static {v0, p0}, Lcom/android/server/input/LenovoKeyboardMicLed;->setMuteLed(IZ)V

    return-void
.end method

.method private static setMuteLed(IZ)V
    .locals 6

    const-string v0, "vendor.lenovo.hardware.keyboard.IKeyboard/default"

    invoke-static {v0}, Landroid/os/ServiceManager;->getService(Ljava/lang/String;)Landroid/os/IBinder;

    move-result-object v0

    if-nez v0, :cond_binder

    const-string v1, "TB710FU-MicLed"

    const-string v2, "Lenovo keyboard HAL is not registered; LED not updated"

    invoke-static {v1, v2}, Landroid/util/Slog;->w(Ljava/lang/String;Ljava/lang/String;)I

    return-void

    :cond_binder
    invoke-static {}, Landroid/os/Parcel;->obtain()Landroid/os/Parcel;

    move-result-object v1

    invoke-static {}, Landroid/os/Parcel;->obtain()Landroid/os/Parcel;

    move-result-object v2

    :try_start_0
    const-string v3, "vendor.lenovo.hardware.keyboard.IKeyboard"

    invoke-virtual {v1, v3}, Landroid/os/Parcel;->writeInterfaceToken(Ljava/lang/String;)V

    invoke-virtual {v1, p0}, Landroid/os/Parcel;->writeInt(I)V

    if-eqz p1, :cond_unmuted

    const/4 v3, 0x1

    goto :goto_state

    :cond_unmuted
    const/4 v3, 0x0

    :goto_state
    invoke-virtual {v1, v3}, Landroid/os/Parcel;->writeInt(I)V

    const/4 v3, 0x0

    invoke-virtual {v1, v3}, Landroid/os/Parcel;->writeInt(I)V

    const/4 v4, 0x1

    const/4 v5, 0x0

    invoke-interface {v0, v4, v1, v2, v5}, Landroid/os/IBinder;->transact(ILandroid/os/Parcel;Landroid/os/Parcel;I)Z

    move-result v4

    if-nez v4, :cond_reply

    const-string v3, "TB710FU-MicLed"

    const-string v4, "Lenovo keyboard HAL transaction failed"

    invoke-static {v3, v4}, Landroid/util/Slog;->w(Ljava/lang/String;Ljava/lang/String;)I

    goto :goto_done

    :cond_reply
    invoke-virtual {v2}, Landroid/os/Parcel;->readException()V

    invoke-virtual {v2}, Landroid/os/Parcel;->readInt()I

    move-result v5

    const-string v3, "TB710FU-MicLed"

    if-eqz p1, :cond_log_off

    const-string v4, "sent mute ON to Lenovo keyboard HAL (volume=1, mic=3)"

    goto :goto_log

    :cond_log_off
    const-string v4, "sent mute OFF to Lenovo keyboard HAL (volume=2, mic=4)"

    :goto_log
    invoke-static {v3, v4}, Landroid/util/Slog;->i(Ljava/lang/String;Ljava/lang/String;)I

    :goto_done
    :try_end_0
    .catch Ljava/lang/Exception; {:try_start_0 .. :try_end_0} :catch_0

    invoke-virtual {v1}, Landroid/os/Parcel;->recycle()V

    invoke-virtual {v2}, Landroid/os/Parcel;->recycle()V

    return-void

    :catch_0
    move-exception v3

    const-string v4, "TB710FU-MicLed"

    const-string v5, "Lenovo keyboard HAL call failed"

    invoke-static {v4, v5, v3}, Landroid/util/Log;->w(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I

    invoke-virtual {v1}, Landroid/os/Parcel;->recycle()V

    invoke-virtual {v2}, Landroid/os/Parcel;->recycle()V

    return-void
.end method
'''

UPDATE_ANCHOR = '''    .local v2, "isMicrophoneMute":Z
    :goto_1
    if-eqz v2, :cond_2
'''
UPDATE_REPLACEMENT = '''    .local v2, "isMicrophoneMute":Z
    :goto_1
    invoke-static {v2}, Lcom/android/server/input/LenovoKeyboardMicLed;->setMicrophoneMuted(Z)V

    if-eqz v2, :cond_2
'''

VOLUME_ANCHOR = '''    const/high16 v1, -0x80000000

    invoke-virtual {v0, v1}, Landroid/media/AudioManager;->isStreamMute(I)Z

    move-result v0

    if-eqz v0, :cond_0
'''
VOLUME_REPLACEMENT = '''    const/4 v1, 0x3

    invoke-virtual {v0, v1}, Landroid/media/AudioManager;->isStreamMute(I)Z

    move-result v0

    invoke-static {v0}, Lcom/android/server/input/LenovoKeyboardMicLed;->setVolumeMuted(Z)V

    if-eqz v0, :cond_0
'''

START_ANCHOR = '''    .line 181
    return-void
.end method
'''
START_REPLACEMENT = '''    iget-object v0, p0, Lcom/android/server/input/KeyboardLedController;->mHandler:Landroid/os/Handler;

    const/4 v1, 0x2

    invoke-static {v0, v1}, Landroid/os/Message;->obtain(Landroid/os/Handler;I)Landroid/os/Message;

    move-result-object v1

    iget-object v0, p0, Lcom/android/server/input/KeyboardLedController;->mHandler:Landroid/os/Handler;

    invoke-virtual {v0, v1}, Landroid/os/Handler;->sendMessage(Landroid/os/Message;)Z

    iget-object v0, p0, Lcom/android/server/input/KeyboardLedController;->mHandler:Landroid/os/Handler;

    const/4 v1, 0x3

    invoke-static {v0, v1}, Landroid/os/Message;->obtain(Landroid/os/Handler;I)Landroid/os/Message;

    move-result-object v1

    iget-object v0, p0, Lcom/android/server/input/KeyboardLedController;->mHandler:Landroid/os/Handler;

    invoke-virtual {v0, v1}, Landroid/os/Handler;->sendMessage(Landroid/os/Message;)Z

    .line 181
    return-void
.end method
'''

CHANGED_ANCHOR = '''    .end local v1    # "msg":Landroid/os/Message;
    :cond_2
    return-void
.end method

.method public onInputDeviceRemoved(I)V
'''
CHANGED_REPLACEMENT = '''    .end local v1    # "msg":Landroid/os/Message;
    :cond_2
    invoke-direct {p0}, Lcom/android/server/input/KeyboardLedController;->updateMicMuteLedState()V

    invoke-direct {p0}, Lcom/android/server/input/KeyboardLedController;->updateVolumeMuteLedState()V

    return-void
.end method

.method public onInputDeviceRemoved(I)V
'''

RECEIVER_ANCHOR = '''    .local v0, "streamType":I
    const/high16 v1, -0x80000000

    if-ne v0, v1, :cond_0
'''
RECEIVER_REPLACEMENT = '''    .local v0, "streamType":I
    const/4 v1, 0x3

    if-ne v0, v1, :cond_0
'''


class Skip(Exception):
    """This jar's input controller does not have the expected anchors; leave it alone."""


def patch_smali(smali):
    if HELPER_CLASS in smali:
        raise Skip('已经打过补丁')
    methods = (
        ('updateMicMuteLedState', '.method private updateMicMuteLedState()V', UPDATE_ANCHOR),
        ('updateVolumeMuteLedState', '.method private updateVolumeMuteLedState()V', VOLUME_ANCHOR),
        ('systemRunning', '.method public systemRunning()V', START_ANCHOR),
        ('onInputDeviceChanged', '.method public onInputDeviceChanged(I)V', CHANGED_ANCHOR),
    )
    for name, signature, anchor in methods:
        count = smali.count(anchor)
        start = smali.find(signature)
        end = smali.find('\n.end method', start) if start >= 0 else -1
        anchor_pos = smali.find(anchor)
        inside = 0 <= start <= anchor_pos < end if start >= 0 and end >= 0 else False
        if count != 1 or not inside or smali.find(signature, start + 1) >= 0:
            raise Skip(f'{name} 的锚点有 {count} 处或不在该方法内（应为 1 处且位于方法内）')
    smali = smali.replace(UPDATE_ANCHOR, UPDATE_REPLACEMENT, 1)
    smali = smali.replace(VOLUME_ANCHOR, VOLUME_REPLACEMENT, 1)
    smali = smali.replace(START_ANCHOR, START_REPLACEMENT, 1)
    smali = smali.replace(CHANGED_ANCHOR, CHANGED_REPLACEMENT, 1)
    if (HELPER_CALL not in smali or VOLUME_HELPER_CALL not in smali
            or MARK not in HELPER_SMALI or 'setVolumeMuted' not in HELPER_SMALI):
        raise SourceError('keyboardled：补丁后的 controller 里没有预期调用')
    return smali


def patch_receiver(smali):
    count = smali.count(RECEIVER_ANCHOR)
    if count != 1:
        raise Skip(f'音量静音广播接收器的锚点有 {count} 处（应为 1）')
    return smali.replace(RECEIVER_ANCHOR, RECEIVER_REPLACEMENT, 1)


def build(jar, out_jar, work=None):
    """Patched copy of services.jar at out_jar; returns a framework.json result dict."""
    src_sha = hashlib.sha256(open(jar, 'rb').read()).hexdigest()
    res = {'patched': False, 'source_sha256': src_sha, 'applied': []}
    t = miuicamera.tools()
    # services.jar contains deeply nested Kotlin smali paths; on Windows the build directory under
    # work/build/framework/... pushes them past MAX_PATH. Use a short unique directory on the same
    # drive and delete it with the extended-length prefix there.
    drive = os.path.splitdrive(os.path.abspath(jar))[0] + os.sep if os.name == 'nt' else None
    work = tempfile.mkdtemp(prefix='tbl-', dir=drive)
    try:
        with zipfile.ZipFile(jar) as z:
            names = z.namelist()
            if len(set(names)) != len(names):
                raise SourceError('services.jar 里有重名的条目：不打补丁')
            dexes = [n for n in names if re.fullmatch(r'classes\d*\.dex', n)]
            if not dexes:
                res['reason'] = 'services.jar 里没有 dex'
                return res
            dex_jar = os.path.join(work, 'dex-only.jar')
            with zipfile.ZipFile(dex_jar, 'w', zipfile.ZIP_DEFLATED) as d:
                for n in dexes:
                    d.writestr(n, z.read(n))
        dec = os.path.join(work, 'decoded')
        miuicamera.run([t['apktool'], 'd', '-r', '-f', '-o', dec, dex_jar], 'apktool 解包 services 的 dex')
        hits = sorted(os.path.relpath(os.path.join(r, CLASS), dec).replace(os.sep, '/') for r in
                      (os.path.join(dec, d) for d in os.listdir(dec) if d == 'smali' or d.startswith('smali_'))
                      if os.path.isfile(os.path.join(r, CLASS)))
        if len(hits) != 1:
            res['reason'] = f'{CLASS} 有 {len(hits)} 份（应为 1）'
            return res
        cls = os.path.join(dec, *hits[0].split('/'))
        receiver = os.path.join(os.path.dirname(cls), RECEIVER_CLASS)
        if not os.path.isfile(receiver):
            res['reason'] = f'services.jar 里找不到 {RECEIVER_CLASS}'
            return res
        try:
            text = patch_smali(open(cls, encoding='utf-8').read())
            receiver_text = patch_receiver(open(receiver, encoding='utf-8').read())
        except Skip as e:
            res['reason'] = str(e)
            return res
        open(cls, 'w', encoding='utf-8', newline='\n').write(text)
        open(receiver, 'w', encoding='utf-8', newline='\n').write(receiver_text)
        top = hits[0].split('/', 1)[0]
        helper = os.path.join(dec, top, HELPER)
        os.makedirs(os.path.dirname(helper), exist_ok=True)
        open(helper, 'w', encoding='utf-8', newline='\n').write(HELPER_SMALI)
        rebuilt = os.path.join(work, 'rebuilt.jar')
        miuicamera.run([t['apktool'], 'b', '-o', rebuilt, dec], 'apktool 重新打包 services 的 dex')
        dex = miuicamera._dex_of(hits[0])
        with zipfile.ZipFile(rebuilt) as r:
            new = r.read(dex)
        for mark in (MARK.encode(), b'LenovoKeyboardMicLed', b'setVolumeMuted', b'setMicrophoneMuted'):
            if mark not in new:
                raise SourceError(f'services：重新打包后的 {dex} 里没有 {mark!r}')
        unaligned = os.path.join(work, 'unaligned.jar')
        miuicamera.repack(jar, unaligned, {dex: new}, drop=None, label='services')
        aligned = os.path.join(work, 'aligned.jar')
        miuicamera.run([t['zipalign'], '-f', '-p', '4', unaligned, aligned], 'zipalign services.jar')
        with zipfile.ZipFile(jar) as z, zipfile.ZipFile(aligned) as g:
            if g.namelist() != z.namelist() or g.testzip() is not None:
                raise SourceError('services：重新打包后的条目和原 jar 对不上（或校验和不对）')
            changed = [n for n in names if z.getinfo(n).CRC != g.getinfo(n).CRC]
            if changed != [dex]:
                raise SourceError(f'services：内容变了的条目是 {changed}，应只有 {dex}')
        shutil.copyfile(aligned, out_jar)
        res.update(patched=True, applied=['lenovo_mic_led', 'lenovo_volume_mute_led'], dex=dex,
                   output_sha256=hashlib.sha256(open(out_jar, 'rb').read()).hexdigest(),
                   tools=miuicamera.versions(t))
        return res
    finally:
        shutil.rmtree('\\\\?\\' + work if os.name == 'nt' else work, ignore_errors=True)
