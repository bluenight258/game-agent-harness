// NEON RANGE 街机打靶游戏模式实现
#include "NeonRangeGameMode.h"
#include "NeonRangeCharacter.h"
#include "NeonRangeHUD.h"
#include "NeonAudioSynth.h"
#include "Components/TextRenderComponent.h"
#include "Engine/TextRenderActor.h"
#include "Engine/World.h"
#include "EngineUtils.h"

ANeonRangeGameMode::ANeonRangeGameMode()
{
	PrimaryActorTick.bCanEverTick = true;
	DefaultPawnClass = ANeonRangeCharacter::StaticClass();
	HUDClass = ANeonRangeHUD::StaticClass();
}

void ANeonRangeGameMode::BeginPlay()
{
	Super::BeginPlay();

	// 定位由 Harness 放置在靶场正上方墙体的 3D TextRenderActor 记分牌
	for (TActorIterator<ATextRenderActor> It(GetWorld()); It; ++It)
	{
		if (It->ActorHasTag(TEXT("Scoreboard")))
		{
			CachedScoreboard = *It;
			break;
		}
	}

	// 若关卡中尚无 Harness 预设靶标，则生成一组初始展示靶
	if (CountActiveShootableTargets() == 0)
	{
		SpawnInitialShowcaseTargets();
	}
	MatchState = ENeonGameState::Ready;
	TimeRemaining = 60.0f;
	SyncWorldScoreboard();
}

void ANeonRangeGameMode::StartNewMatch()
{
	Score = 0;
	Combo = 0;
	MaxCombo = 0;
	ComboTimer = 0.0f;
	Wave = 1;
	TimeRemaining = 60.0f;
	LastWholeSecond = 60;
	ShotsFired = 0;
	ShotsHit = 0;
	TargetsDestroyed = 0;
	BullseyeCount = 0;
	SpawnCooldown = 0.15f;
	BonusCooldown = 9.0f;
	DecoyCooldown = 13.0f;
	ActivePopups.Reset();
	MatchState = ENeonGameState::Playing;

	ClearDynamicTargets(true);
	SpawnInitialShowcaseTargets();
	SyncWorldScoreboard();
	NeonAudioSynth::PlayTick(GetWorld(), true);
}

void ANeonRangeGameMode::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);

	// 更新 3D 飘字寿命
	for (int32 i = ActivePopups.Num() - 1; i >= 0; --i)
	{
		ActivePopups[i].Age += DeltaTime;
		ActivePopups[i].WorldPos.Z += 68.0f * DeltaTime;
		if (ActivePopups[i].Age >= ActivePopups[i].Duration)
		{
			ActivePopups.RemoveAtSwap(i);
		}
	}

	if (MatchState != ENeonGameState::Playing)
	{
		return;
	}

	// 倒计时与最后 10 秒脉冲提示音
	TimeRemaining = FMath::Max(0.0f, TimeRemaining - DeltaTime);
	const int32 WholeSec = FMath::CeilToInt(TimeRemaining);
	if (WholeSec != LastWholeSecond)
	{
		LastWholeSecond = WholeSec;
		if (WholeSec > 0 && WholeSec <= 10)
		{
			NeonAudioSynth::PlayTick(GetWorld(), WholeSec <= 3);
		}
		SyncWorldScoreboard();
	}

	if (TimeRemaining <= 0.0f)
	{
		MatchState = ENeonGameState::GameOver;
		HighScore = FMath::Max(HighScore, Score);
		ClearDynamicTargets(true);
		SyncWorldScoreboard();
		NeonAudioSynth::PlayGameOver(GetWorld());
		return;
	}

	// 连击衰减
	if (Combo > 0)
	{
		ComboTimer -= DeltaTime;
		if (ComboTimer <= 0.0f)
		{
			Combo = 0;
			ComboTimer = 0.0f;
			SyncWorldScoreboard();
		}
	}

	// 动态波次升级（每击毁 7 个靶子升一波）
	Wave = 1 + (TargetsDestroyed / 7);
	const int32 DesiredTargets = FMath::Clamp(5 + (Wave - 1), 5, 9);

	SpawnCooldown -= DeltaTime;
	if (SpawnCooldown <= 0.0f && CountActiveShootableTargets() < DesiredTargets)
	{
		SpawnWaveTarget(false, false);
		SpawnCooldown = FMath::Max(0.28f, 0.72f - Wave * 0.06f);
	}

	// 限时流金加时靶
	BonusCooldown -= DeltaTime;
	if (BonusCooldown <= 0.0f)
	{
		SpawnWaveTarget(true, false);
		BonusCooldown = FMath::FRandRange(10.5f, 15.0f);
	}

	// 第 2 波起穿插绯红诱饵靶考验扳机纪律
	if (Wave >= 2)
	{
		DecoyCooldown -= DeltaTime;
		if (DecoyCooldown <= 0.0f)
		{
			SpawnWaveTarget(false, true);
			DecoyCooldown = FMath::FRandRange(11.0f, 16.0f);
		}
	}
}

void ANeonRangeGameMode::RegisterShotFired()
{
	if (MatchState == ENeonGameState::Ready)
	{
		MatchState = ENeonGameState::Playing;
		Score = 0;
		Combo = 0;
		MaxCombo = 0;
		ShotsFired = 0;
		ShotsHit = 0;
		TargetsDestroyed = 0;
		BullseyeCount = 0;
		TimeRemaining = 60.0f;
		LastWholeSecond = 60;
	}
	if (MatchState == ENeonGameState::Playing)
	{
		ShotsFired += 1;
	}
}

void ANeonRangeGameMode::RegisterTargetHit(const FNeonHitFeedback& Feedback, const FVector& ImpactPoint)
{
	if (MatchState != ENeonGameState::Playing)
	{
		return;
	}

	if (Feedback.bIsDecoy)
	{
		Score = FMath::Max(0, Score + Feedback.PointsDelta);
		Combo = 0;
		ComboTimer = 0.0f;
		PushPopup(ImpactPoint, FString::Printf(TEXT("DECOY %d"), Feedback.PointsDelta), FLinearColor(1.0f, 0.2f, 0.3f, 1.0f), 1.05f);
		NeonAudioSynth::PlayDecoyBuzz(GetWorld());
		SyncWorldScoreboard();
		return;
	}

	ShotsHit += 1;
	Combo += 1;
	MaxCombo = FMath::Max(MaxCombo, Combo);
	ComboTimer = kComboDecayTime;

	const int32 Mult = GetMultiplier();
	const int32 FinalPoints = Feedback.PointsDelta * Mult;
	Score += FinalPoints;
	HighScore = FMath::Max(HighScore, Score);

	if (Feedback.bBullseye)
	{
		BullseyeCount += 1;
	}

	if (Feedback.TimeBonusSeconds > 0.0f)
	{
		TimeRemaining = FMath::Min(99.0f, TimeRemaining + Feedback.TimeBonusSeconds);
	}

	if (Feedback.bKilled)
	{
		TargetsDestroyed += 1;
		if (Feedback.bIsBonus)
		{
			PushPopup(ImpactPoint, FString::Printf(TEXT("+%d  +%.0fs BONUS!"), FinalPoints, Feedback.TimeBonusSeconds), FLinearColor(1.0f, 0.90f, 0.25f, 1.0f), 1.15f);
			NeonAudioSynth::PlayGoldBonus(GetWorld());
		}
		else if (Feedback.bBullseye)
		{
			PushPopup(ImpactPoint, FString::Printf(TEXT("BULLSEYE +%d"), FinalPoints), FLinearColor(0.35f, 1.0f, 0.72f, 1.0f), 0.95f);
			NeonAudioSynth::PlayHitPing(GetWorld(), Combo, true);
		}
		else
		{
			PushPopup(ImpactPoint, FString::Printf(TEXT("+%d"), FinalPoints), Feedback.AccentColor, 0.80f);
			NeonAudioSynth::PlayTargetShatter(GetWorld(), Combo);
		}
	}
	else
	{
		PushPopup(ImpactPoint, Feedback.bBullseye ? TEXT("CRIT!") : TEXT("ARMOR"), FLinearColor(0.85f, 0.72f, 1.0f, 1.0f), 0.55f);
		NeonAudioSynth::PlayHitPing(GetWorld(), Combo, Feedback.bBullseye);
	}

	SyncWorldScoreboard();
}

void ANeonRangeGameMode::RegisterShotMissed()
{
	if (MatchState != ENeonGameState::Playing)
	{
		return;
	}
	if (Combo > 0)
	{
		Combo = 0;
		ComboTimer = 0.0f;
		SyncWorldScoreboard();
	}
}

int32 ANeonRangeGameMode::GetMultiplier() const
{
	if (Combo >= 12) return 5;
	if (Combo >= 8)  return 4;
	if (Combo >= 5)  return 3;
	if (Combo >= 2)  return 2;
	return 1;
}

float ANeonRangeGameMode::GetComboMeterRatio() const
{
	return (Combo > 0) ? FMath::Clamp(ComboTimer / kComboDecayTime, 0.0f, 1.0f) : 0.0f;
}

float ANeonRangeGameMode::GetAccuracyPercent() const
{
	if (ShotsFired <= 0) return 100.0f;
	return FMath::Clamp((static_cast<float>(ShotsHit) / static_cast<float>(ShotsFired)) * 100.0f, 0.0f, 100.0f);
}

FString ANeonRangeGameMode::GetRankLetter() const
{
	if (Score >= 8500) return TEXT("S+");
	if (Score >= 5500) return TEXT("S");
	if (Score >= 3200) return TEXT("A");
	if (Score >= 1600) return TEXT("B");
	return TEXT("C");
}

void ANeonRangeGameMode::ClearDynamicTargets(bool bIncludeHarnessPlaced)
{
	TArray<ANeonRangeTarget*> ToDestroy;
	for (TActorIterator<ANeonRangeTarget> It(GetWorld()); It; ++It)
	{
		if (bIncludeHarnessPlaced || !It->bPlacedByHarness)
		{
			ToDestroy.Add(*It);
		}
	}
	for (ANeonRangeTarget* T : ToDestroy)
	{
		if (IsValid(T))
		{
			T->Destroy();
		}
	}
}

int32 ANeonRangeGameMode::CountActiveShootableTargets() const
{
	int32 Count = 0;
	for (TActorIterator<ANeonRangeTarget> It(GetWorld()); It; ++It)
	{
		if (IsValid(*It) && It->TargetType != ENeonTargetType::Decoy && It->TargetType != ENeonTargetType::Bonus)
		{
			Count += 1;
		}
	}
	return Count;
}

void ANeonRangeGameMode::SpawnInitialShowcaseTargets()
{
	UWorld* World = GetWorld();
	if (!World) return;

	struct FSlot { float X; float Y; float Z; ENeonTargetType Type; float AmpY; float AmpZ; float Spd; };
	const FSlot Slots[] = {
		{ 1050.0f, -420.0f, 190.0f, ENeonTargetType::Standard, 85.0f,  0.0f,  1.2f },
		{ 1050.0f,  420.0f, 190.0f, ENeonTargetType::Standard, 85.0f,  0.0f,  1.35f },
		{ 1650.0f,    0.0f, 235.0f, ENeonTargetType::Heavy,    130.0f, 18.0f, 1.15f },
		{ 1750.0f, -600.0f, 270.0f, ENeonTargetType::Swift,    160.0f, 35.0f, 2.25f },
		{ 1750.0f,  600.0f, 270.0f, ENeonTargetType::Swift,    160.0f, 35.0f, 2.40f },
		{ 2350.0f,  -80.0f, 320.0f, ENeonTargetType::Standard, 220.0f, 28.0f, 1.65f },
	};

	FActorSpawnParameters Params;
	Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	for (const FSlot& S : Slots)
	{
		if (ANeonRangeTarget* T = World->SpawnActor<ANeonRangeTarget>(ANeonRangeTarget::StaticClass(), FVector(S.X, S.Y, S.Z), FRotator::ZeroRotator, Params))
		{
			T->ConfigurePreset(S.Type, FVector(S.X, S.Y, S.Z), S.AmpY, S.AmpZ, S.Spd, 0.0f);
		}
	}
}

void ANeonRangeGameMode::SpawnWaveTarget(bool bForceBonus, bool bForceDecoy)
{
	UWorld* World = GetWorld();
	if (!World) return;

	const float LanesX[3] = { 1020.0f, 1720.0f, 2420.0f };
	const int32 LaneIdx = bForceBonus ? FMath::RandRange(1, 2) : FMath::RandRange(0, 2);

	// 挑选与现有靶标保持间距的锚点，避免重叠遮挡
	FVector ChosenAnchor(LanesX[LaneIdx], 0.0f, 220.0f);
	for (int32 Attempt = 0; Attempt < 12; ++Attempt)
	{
		const float CandX = LanesX[LaneIdx] + FMath::FRandRange(-130.0f, 130.0f);
		const float CandY = FMath::FRandRange(-780.0f, 780.0f);
		const float CandZ = FMath::FRandRange(155.0f, 390.0f);
		const FVector Cand(CandX, CandY, CandZ);

		bool bClear = true;
		for (TActorIterator<ANeonRangeTarget> It(World); It; ++It)
		{
			if (FVector::DistSquared(It->GetActorLocation(), Cand) < 220.0f * 220.0f)
			{
				bClear = false;
				break;
			}
		}
		ChosenAnchor = Cand;
		if (bClear) break;
	}

	ENeonTargetType Type = ENeonTargetType::Standard;
	float Life = 0.0f;
	float AmpY = FMath::FRandRange(60.0f, 170.0f + Wave * 22.0f);
	float AmpZ = FMath::FRandRange(0.0f, 26.0f + Wave * 6.0f);
	float Spd = FMath::FRandRange(1.1f, 1.8f + Wave * 0.22f);

	if (bForceBonus)
	{
		Type = ENeonTargetType::Bonus;
		Life = 5.2f;
		AmpY = FMath::FRandRange(180.0f, 320.0f);
		AmpZ = FMath::FRandRange(48.0f, 92.0f);
		Spd = FMath::FRandRange(2.4f, 3.2f);
	}
	else if (bForceDecoy)
	{
		Type = ENeonTargetType::Decoy;
		Life = 6.5f;
		AmpY = FMath::FRandRange(120.0f, 240.0f);
		AmpZ = 20.0f;
		Spd = 1.9f;
	}
	else
	{
		const float Roll = FMath::FRand();
		if (Roll < FMath::Min(0.32f, 0.14f + Wave * 0.04f))
		{
			Type = ENeonTargetType::Heavy;
			AmpY *= 0.72f;
			Spd *= 0.80f;
		}
		else if (Roll < FMath::Min(0.66f, 0.36f + Wave * 0.06f))
		{
			Type = ENeonTargetType::Swift;
			AmpY *= 1.35f;
			AmpZ += 24.0f;
			Spd *= 1.48f;
		}
	}

	FActorSpawnParameters Params;
	Params.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	if (ANeonRangeTarget* Target = World->SpawnActor<ANeonRangeTarget>(ANeonRangeTarget::StaticClass(), ChosenAnchor, FRotator::ZeroRotator, Params))
	{
		Target->ConfigurePreset(Type, ChosenAnchor, AmpY, AmpZ, Spd, Life);
	}
}

void ANeonRangeGameMode::PushPopup(const FVector& Pos, const FString& Text, const FLinearColor& Color, float Duration)
{
	FNeonScorePopup P;
	P.WorldPos = Pos + FVector(0.0f, 0.0f, 26.0f);
	P.Text = Text;
	P.Color = Color;
	P.Duration = Duration;
	ActivePopups.Add(P);
}

void ANeonRangeGameMode::SyncWorldScoreboard()
{
	if (!CachedScoreboard.IsValid())
	{
		return;
	}
	if (UTextRenderComponent* TRC = CachedScoreboard->GetTextRender())
	{
		FString Line;
		if (MatchState == ENeonGameState::Ready)
		{
			Line = TEXT("NEON RANGE  |  SHOOT ANY TARGET TO START");
		}
		else if (MatchState == ENeonGameState::GameOver)
		{
			Line = FString::Printf(TEXT("FINISH  |  SCORE %d  |  RANK %s  |  PRESS [F] RETRY"), Score, *GetRankLetter());
		}
		else
		{
			Line = FString::Printf(TEXT("SCORE %05d   |   x%d COMBO   |   WAVE %d   |   %02ds"),
				Score, GetMultiplier(), Wave, FMath::CeilToInt(TimeRemaining));
		}
		TRC->SetText(FText::FromString(Line));
	}
}
