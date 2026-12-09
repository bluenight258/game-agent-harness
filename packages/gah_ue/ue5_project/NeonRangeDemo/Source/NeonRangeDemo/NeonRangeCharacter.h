// NEON RANGE 第一人称双武器射击角色（Pulse Rifle + Railgun + 动态枪模 + Lumen 枪口闪光）
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Character.h"
#include "NeonRangeCharacter.generated.h"

class UCameraComponent;
class USceneComponent;
class UStaticMeshComponent;
class UPointLightComponent;
class UMaterialInstanceDynamic;

UENUM(BlueprintType)
enum class ENeonWeaponMode : uint8
{
	PulseRifle, // [1] 全自动脉冲步枪：30发 / 射速快 / 1伤害
	Railgun     // [2] 磁轨狙击枪：6发 / 一枪3伤破甲 / 高能流金光束
};

UCLASS()
class NEONRANGEDEMO_API ANeonRangeCharacter : public ACharacter
{
	GENERATED_BODY()

public:
	ANeonRangeCharacter();

	virtual void BeginPlay() override;
	virtual void Tick(float DeltaTime) override;
	virtual void SetupPlayerInputComponent(class UInputComponent* PlayerInputComponent) override;

	ENeonWeaponMode GetWeaponMode() const { return WeaponMode; }
	int32 GetCurrentAmmo() const { return CurrentAmmo; }
	int32 GetMaxAmmo() const;
	bool IsReloading() const { return bIsReloading; }
	float GetReloadProgress() const;
	bool IsADS() const { return bIsADS; }
	float GetCrosshairBloom() const { return CrosshairBloom; }
	float GetHitmarkerAlpha() const { return FMath::Clamp(HitmarkerTimer / 0.20f, 0.0f, 1.0f); }
	FLinearColor GetHitmarkerColor() const { return HitmarkerColor; }
	bool WasLastHitCrit() const { return bLastHitCrit; }
	FLinearColor GetWeaponAccentColor() const;

private:
	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UCameraComponent> FirstPersonCamera;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<USceneComponent> WeaponPivot;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> GunBody;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> GunBarrel;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> GunRailGlow;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> GunOpticFrame;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UStaticMeshComponent> MuzzleCore;

	UPROPERTY(VisibleAnywhere)
	TObjectPtr<UPointLightComponent> MuzzleLight;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> BodyMID;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> RailMID;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> MuzzleMID;

	ENeonWeaponMode WeaponMode = ENeonWeaponMode::PulseRifle;
	int32 PulseAmmo = 30;
	int32 RailAmmo = 6;
	int32 CurrentAmmo = 30;

	bool bFireHeld = false;
	bool bIsADS = false;
	bool bIsReloading = false;
	bool bCursorFree = false;

	float FireCooldown = 0.0f;
	float ReloadTimer = 0.0f;
	float ReloadDuration = 1.05f;

	float RecoilOffset = 0.0f;
	float RecoilPitch = 0.0f;
	float MuzzleFlashTimer = 0.0f;
	float WalkBobPhase = 0.0f;
	FVector2D SwayOffset = FVector2D::ZeroVector;
	float CrosshairBloom = 0.0f;

	float HitmarkerTimer = 0.0f;
	FLinearColor HitmarkerColor = FLinearColor::White;
	bool bLastHitCrit = false;

	void OnFirePressed();
	void OnFireReleased();
	void OnADSPressed();
	void OnADSReleased();
	void SelectPulseRifle();
	void SelectRailgun();
	void OnReloadOrRestart();
	void OnQuickRestart();
	void ToggleCursorCapture();

	void ExecuteShot();
	void BeginReload();
	void ApplyWeaponColors();
};
