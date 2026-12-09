// 可由 UE5 Agent Harness 摆放与校验的多类型霓虹战术靶标 Actor
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "NeonRangeTarget.generated.h"

class USceneComponent;
class UStaticMeshComponent;
class UMaterialInstanceDynamic;

UENUM(BlueprintType)
enum class ENeonTargetType : uint8
{
	Standard UMETA(DisplayName = "Standard Cyan (+100)"),
	Swift    UMETA(DisplayName = "Swift Amber (+200)"),
	Heavy    UMETA(DisplayName = "Heavy Violet 3HP (+350)"),
	Bonus    UMETA(DisplayName = "Gold Bonus (+500 +3s)"),
	Decoy    UMETA(DisplayName = "Crimson Decoy (-150)")
};

USTRUCT(BlueprintType)
struct FNeonHitFeedback
{
	GENERATED_BODY()

	UPROPERTY()
	bool bKilled = false;

	UPROPERTY()
	bool bBullseye = false;

	UPROPERTY()
	bool bIsDecoy = false;

	UPROPERTY()
	bool bIsBonus = false;

	UPROPERTY()
	int32 PointsDelta = 0;

	UPROPERTY()
	float TimeBonusSeconds = 0.0f;

	UPROPERTY()
	FLinearColor AccentColor = FLinearColor(0.22f, 0.74f, 0.97f, 1.0f);
};

UCLASS(Blueprintable)
class NEONRANGEDEMO_API ANeonRangeTarget : public AActor
{
	GENERATED_BODY()

public:
	ANeonRangeTarget();

	/** 供 Harness 反射配置与 Write->Read-Back->Diff 校验的可编辑属性。 */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	ENeonTargetType TargetType = ENeonTargetType::Standard;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	int32 MaxHealth = 1;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	int32 ScoreValue = 100;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	float MoveAmplitudeY = 120.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	float MoveAmplitudeZ = 0.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	float MoveSpeed = 1.6f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	float MaxLifetime = 0.0f; // 0 表示常驻直到被击毁

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "NeonRange|Target")
	bool bPlacedByHarness = false;

	void ConfigurePreset(ENeonTargetType InType, const FVector& InAnchor, float InAmpY, float InAmpZ, float InSpeed, float InLifetime = 0.0f);
	void RefreshVisuals();

	/** 处理子弹命中，返回击毁/暴击/分值反馈。 */
	FNeonHitFeedback ApplyShotHit(int32 Damage, const FVector& ImpactPoint, const FVector& ImpactNormal);

	virtual void OnConstruction(const FTransform& Transform) override;
	virtual void BeginPlay() override;
	virtual void Tick(float DeltaTime) override;

	FLinearColor GetAccentColor() const { return AccentColor; }

private:
	UPROPERTY(VisibleAnywhere)
	TObjectPtr<USceneComponent> PivotRoot;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> OuterFrame;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> GlowRing;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> BullseyeCore;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> HealthBarMesh;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> FrameMID;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> RingMID;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CoreMID;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> HealthMID;

	FVector AnchorLocation = FVector::ZeroVector;
	FLinearColor AccentColor = FLinearColor(0.22f, 0.74f, 0.97f, 1.0f);
	int32 CurrentHealth = 1;
	float PhaseOffset = 0.0f;
	float AliveTime = 0.0f;
	float SpawnAnim = 0.0f;
	float FlashTimer = 0.0f;
	float ScalePunch = 0.0f;
	float TargetScaleBase = 1.0f;
	float BullseyeRadius = 22.0f;
	bool bInitializedAnchor = false;

	void UpdateHealthBar();
};
