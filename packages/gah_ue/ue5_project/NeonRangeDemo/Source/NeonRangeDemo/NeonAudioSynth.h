// 离线程序化 PCM 科幻音效合成器（无需外部 WAV 资源）
#pragma once

#include "CoreMinimal.h"

class UWorld;

namespace NeonAudioSynth
{
	void PlayPulseShot(UWorld* World);
	void PlayRailgunShot(UWorld* World);
	void PlayHitPing(UWorld* World, int32 ComboCount, bool bBullseye);
	void PlayTargetShatter(UWorld* World, int32 ComboCount);
	void PlayGoldBonus(UWorld* World);
	void PlayDecoyBuzz(UWorld* World);
	void PlayReloadClick(UWorld* World);
	void PlayTick(UWorld* World, bool bUrgent);
	void PlayGameOver(UWorld* World);
}
