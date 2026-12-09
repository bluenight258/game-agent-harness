// 离线程序化 PCM 科幻音效合成器实现
#include "NeonAudioSynth.h"
#include "Engine/World.h"
#include "Kismet/GameplayStatics.h"
#include "Sound/SoundWaveProcedural.h"

namespace
{
	constexpr int32 kSampleRate = 22050;

	void PlayPCM(UWorld* World, const TArray<int16>& Samples, float Volume = 0.25f)
	{
		if (!World || Samples.Num() == 0)
		{
			return;
		}
		USoundWaveProcedural* Wave = NewObject<USoundWaveProcedural>(GetTransientPackage());
		if (!Wave)
		{
			return;
		}
		Wave->SetSampleRate(kSampleRate);
		Wave->NumChannels = 1;
		Wave->Duration = static_cast<float>(Samples.Num()) / static_cast<float>(kSampleRate);
		Wave->SoundGroup = SOUNDGROUP_Effects;
		Wave->bLooping = false;
		Wave->QueueAudio(
			reinterpret_cast<const uint8*>(Samples.GetData()),
			Samples.Num() * sizeof(int16));
		UGameplayStatics::PlaySound2D(World, Wave, Volume, 1.0f, 0.0f);
	}

	int16 FloatToPCM(float V)
	{
		const float Clamped = FMath::Clamp(V, -1.0f, 1.0f);
		return static_cast<int16>(Clamped * 30000.0f);
	}
}

namespace NeonAudioSynth
{
	void PlayPulseShot(UWorld* World)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.095f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		float Phase = 0.0f;
		uint32 Rng = 0x13579BDFu;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			const float Freq = FMath::Lerp(960.0f, 145.0f, FMath::Pow(T, 0.48f));
			Phase += (2.0f * PI * Freq) / kSampleRate;
			Rng = Rng * 1664525u + 1013904223u;
			const float Noise = (static_cast<float>(Rng & 0xFFFF) / 32768.0f) - 1.0f;
			const float Env = FMath::Pow(1.0f - T, 2.2f);
			const float Snap = FMath::Pow(1.0f - T, 9.0f) * Noise * 0.45f;
			Buf[i] = FloatToPCM((FMath::Sin(Phase) * 0.72f + Snap) * Env);
		}
		PlayPCM(World, Buf, 0.24f);
	}

	void PlayRailgunShot(UWorld* World)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.24f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		float PhaseA = 0.0f;
		float PhaseB = 0.0f;
		uint32 Rng = 0x2468ACE1u;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			const float FreqA = FMath::Lerp(1480.0f, 68.0f, FMath::Pow(T, 0.35f));
			const float FreqB = FMath::Lerp(420.0f, 44.0f, FMath::Pow(T, 0.55f));
			PhaseA += (2.0f * PI * FreqA) / kSampleRate;
			PhaseB += (2.0f * PI * FreqB) / kSampleRate;
			Rng = Rng * 1664525u + 1013904223u;
			const float Noise = (static_cast<float>(Rng & 0xFFFF) / 32768.0f) - 1.0f;
			const float Env = FMath::Pow(1.0f - T, 1.7f);
			const float Sig = FMath::Sin(PhaseA) * 0.45f + FMath::Sin(PhaseB) * 0.55f + Noise * FMath::Pow(1.0f - T, 6.0f) * 0.4f;
			Buf[i] = FloatToPCM(FMath::Tanh(Sig * 1.4f) * Env);
		}
		PlayPCM(World, Buf, 0.30f);
	}

	void PlayHitPing(UWorld* World, int32 ComboCount, bool bBullseye)
	{
		const int32 N = static_cast<int32>(kSampleRate * (bBullseye ? 0.14f : 0.085f));
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		const float Semi = FMath::Clamp(static_cast<float>(ComboCount - 1), 0.0f, 12.0f);
		const float BaseF = (bBullseye ? 1046.5f : 740.0f) * FMath::Pow(2.0f, Semi / 12.0f);
		float Phase = 0.0f;
		float Phase2 = 0.0f;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			Phase += (2.0f * PI * BaseF) / kSampleRate;
			Phase2 += (2.0f * PI * BaseF * 1.5f) / kSampleRate;
			const float Env = FMath::Sin(FMath::Min(1.0f, T * 18.0f) * PI * 0.5f) * FMath::Pow(1.0f - T, 2.3f);
			const float Sig = FMath::Sin(Phase) * 0.7f + (bBullseye ? FMath::Sin(Phase2) * 0.4f : 0.0f);
			Buf[i] = FloatToPCM(Sig * Env);
		}
		PlayPCM(World, Buf, bBullseye ? 0.28f : 0.20f);
	}

	void PlayTargetShatter(UWorld* World, int32 ComboCount)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.16f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		const float Boost = 1.0f + FMath::Clamp(ComboCount, 0, 10) * 0.055f;
		float P1 = 0.0f, P2 = 0.0f;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			P1 += (2.0f * PI * 587.3f * Boost) / kSampleRate;
			P2 += (2.0f * PI * 880.0f * Boost) / kSampleRate;
			const float Env = FMath::Pow(1.0f - T, 2.0f);
			Buf[i] = FloatToPCM((FMath::Sin(P1) * 0.45f + FMath::Sin(P2) * 0.55f) * Env);
		}
		PlayPCM(World, Buf, 0.22f);
	}

	void PlayGoldBonus(UWorld* World)
	{
		const float Notes[3] = { 880.0f, 1174.66f, 1567.98f };
		const int32 NoteLen = static_cast<int32>(kSampleRate * 0.075f);
		TArray<int16> Buf;
		Buf.SetNumZeroed(NoteLen * 3);
		for (int32 n = 0; n < 3; ++n)
		{
			float Phase = 0.0f;
			for (int32 i = 0; i < NoteLen; ++i)
			{
				const float T = static_cast<float>(i) / static_cast<float>(NoteLen);
				Phase += (2.0f * PI * Notes[n]) / kSampleRate;
				const float Env = FMath::Pow(1.0f - T, 1.5f);
				Buf[n * NoteLen + i] = FloatToPCM(FMath::Sin(Phase) * Env * 0.85f);
			}
		}
		PlayPCM(World, Buf, 0.28f);
	}

	void PlayDecoyBuzz(UWorld* World)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.22f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		float Phase = 0.0f;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			const float F = FMath::Lerp(190.0f, 115.0f, T);
			Phase += (2.0f * PI * F) / kSampleRate;
			const float Saw = FMath::Fmod(Phase / (2.0f * PI), 1.0f) * 2.0f - 1.0f;
			const float Env = FMath::Pow(1.0f - T, 1.4f);
			Buf[i] = FloatToPCM(Saw * 0.55f * Env);
		}
		PlayPCM(World, Buf, 0.26f);
	}

	void PlayReloadClick(UWorld* World)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.14f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		float Phase = 0.0f;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			const float F = (T < 0.45f) ? 480.0f : 720.0f;
			Phase += (2.0f * PI * F) / kSampleRate;
			const float LocalT = (T < 0.45f) ? (T / 0.45f) : ((T - 0.45f) / 0.55f);
			const float Env = FMath::Pow(1.0f - LocalT, 5.0f);
			Buf[i] = FloatToPCM(FMath::Sin(Phase) * Env * 0.65f);
		}
		PlayPCM(World, Buf, 0.20f);
	}

	void PlayTick(UWorld* World, bool bUrgent)
	{
		const int32 N = static_cast<int32>(kSampleRate * 0.055f);
		TArray<int16> Buf;
		Buf.SetNumUninitialized(N);
		float Phase = 0.0f;
		const float F = bUrgent ? 980.0f : 620.0f;
		for (int32 i = 0; i < N; ++i)
		{
			const float T = static_cast<float>(i) / static_cast<float>(N);
			Phase += (2.0f * PI * F) / kSampleRate;
			Buf[i] = FloatToPCM(FMath::Sin(Phase) * FMath::Pow(1.0f - T, 3.0f) * 0.5f);
		}
		PlayPCM(World, Buf, bUrgent ? 0.16f : 0.11f);
	}

	void PlayGameOver(UWorld* World)
	{
		const float Notes[3] = { 659.25f, 523.25f, 783.99f };
		const int32 NoteLen = static_cast<int32>(kSampleRate * 0.12f);
		TArray<int16> Buf;
		Buf.SetNumZeroed(NoteLen * 3);
		for (int32 n = 0; n < 3; ++n)
		{
			float Phase = 0.0f;
			for (int32 i = 0; i < NoteLen; ++i)
			{
				const float T = static_cast<float>(i) / static_cast<float>(NoteLen);
				Phase += (2.0f * PI * Notes[n]) / kSampleRate;
				Buf[n * NoteLen + i] = FloatToPCM(FMath::Sin(Phase) * FMath::Pow(1.0f - T, 1.3f) * 0.8f);
			}
		}
		PlayPCM(World, Buf, 0.26f);
	}
}
