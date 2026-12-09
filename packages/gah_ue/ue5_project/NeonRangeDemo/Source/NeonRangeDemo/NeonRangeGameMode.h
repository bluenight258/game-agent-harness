// NEON RANGE 街机打靶游戏模式：波次导演、连击倍率、计时与 3D 记分牌同步
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "NeonRangeTarget.h"
#include "NeonRangeGameMode.generated.h"

class ATextRenderActor;

UENUM(BlueprintType)
enum class ENeonGameState : uint8
{
	Ready,
	Playing,
	GameOver
};

struct FNeonScorePopup
{
	FVector WorldPos = FVector::ZeroVector;
	FString Text;
	FLinearColor Color = FLinearColor::White;
	float Age = 0.0f;
	float Duration = 0.85f;
};

UCLASS()
class NEONRANGEDEMO_API ANeonRangeGameMode : public AGameModeBase
{
	GENERATED_BODY()

public:
	ANeonRangeGameMode();

	virtual void BeginPlay() override;
	virtual void Tick(float DeltaTime) override;

	/** 开始或立即重置一局 60 秒挑战。 */
	UFUNCTION(BlueprintCallable, Category = "NeonRange")
	void StartNewMatch();

	/** 记录一次开火结果（命中/脱靶）。 */
	void RegisterShotFired();
	void RegisterTargetHit(const FNeonHitFeedback& Feedback, const FVector& ImpactPoint);
	void RegisterShotMissed();

	ENeonGameState GetMatchState() const { return MatchState; }
	int32 GetScore() const { return Score; }
	int32 GetHighScore() const { return HighScore; }
	int32 GetCombo() const { return Combo; }
	int32 GetMaxCombo() const { return MaxCombo; }
	int32 GetMultiplier() const;
	float GetComboMeterRatio() const;
	int32 GetWave() const { return Wave; }
	float GetTimeRemaining() const { return TimeRemaining; }
	int32 GetShotsFired() const { return ShotsFired; }
	int32 GetShotsHit() const { return ShotsHit; }
	int32 GetTargetsDestroyed() const { return TargetsDestroyed; }
	int32 GetBullseyeCount() const { return BullseyeCount; }
	float GetAccuracyPercent() const;
	FString GetRankLetter() const;
	const TArray<FNeonScorePopup>& GetPopups() const { return ActivePopups; }

private:
	ENeonGameState MatchState = ENeonGameState::Ready;
	int32 Score = 0;
	int32 HighScore = 0;
	int32 Combo = 0;
	int32 MaxCombo = 0;
	float ComboTimer = 0.0f;
	static constexpr float kComboDecayTime = 4.2f;

	int32 Wave = 1;
	float TimeRemaining = 60.0f;
	int32 LastWholeSecond = 60;

	int32 ShotsFired = 0;
	int32 ShotsHit = 0;
	int32 TargetsDestroyed = 0;
	int32 BullseyeCount = 0;

	float SpawnCooldown = 0.0f;
	float BonusCooldown = 11.0f;
	float DecoyCooldown = 14.0f;

	TArray<FNeonScorePopup> ActivePopups;
	TWeakObjectPtr<ATextRenderActor> CachedScoreboard;

	void ClearDynamicTargets(bool bIncludeHarnessPlaced);
	int32 CountActiveShootableTargets() const;
	void SpawnWaveTarget(bool bForceBonus = false, bool bForceDecoy = false);
	void SpawnInitialShowcaseTargets();
	void PushPopup(const FVector& Pos, const FString& Text, const FLinearColor& Color, float Duration = 0.85f);
	void SyncWorldScoreboard();
};
