// NEON RANGE 第一人称双武器射击角色实现
#include "NeonRangeCharacter.h"
#include "NeonRangeDemo.h"
#include "NeonRangeGameMode.h"
#include "NeonRangeTarget.h"
#include "NeonVfxActors.h"
#include "NeonAudioSynth.h"
#include "Camera/CameraComponent.h"
#include "Components/CapsuleComponent.h"
#include "Components/InputComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/SceneComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "GameFramework/CharacterMovementComponent.h"
#include "GameFramework/PlayerController.h"
#include "InputCoreTypes.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "UObject/ConstructorHelpers.h"

ANeonRangeCharacter::ANeonRangeCharacter()
{
	PrimaryActorTick.bCanEverTick = true;

	GetCapsuleComponent()->InitCapsuleSize(42.0f, 92.0f);
	bUseControllerRotationYaw = true;
	bUseControllerRotationPitch = false;
	bUseControllerRotationRoll = false;

	if (UCharacterMovementComponent* Move = GetCharacterMovement())
	{
		Move->MaxWalkSpeed = 520.0f;
		Move->JumpZVelocity = 480.0f;
		Move->AirControl = 0.35f;
		Move->BrakingDecelerationWalking = 2400.0f;
	}

	FirstPersonCamera = CreateDefaultSubobject<UCameraComponent>(TEXT("FirstPersonCamera"));
	FirstPersonCamera->SetupAttachment(GetCapsuleComponent());
	FirstPersonCamera->SetRelativeLocation(FVector(0.0f, 0.0f, 68.0f));
	FirstPersonCamera->bUsePawnControlRotation = true;
	FirstPersonCamera->SetFieldOfView(90.0f);

	WeaponPivot = CreateDefaultSubobject<USceneComponent>(TEXT("WeaponPivot"));
	WeaponPivot->SetupAttachment(FirstPersonCamera);
	WeaponPivot->SetRelativeLocation(FVector(42.0f, 20.0f, -18.0f));

	static ConstructorHelpers::FObjectFinder<UStaticMesh> CubeFinder(TEXT("/Engine/BasicShapes/Cube.Cube"));
	static ConstructorHelpers::FObjectFinder<UStaticMesh> CylFinder(TEXT("/Engine/BasicShapes/Cylinder.Cylinder"));

	auto MakeGunPart = [&](const TCHAR* Name, UStaticMesh* InMesh, const FVector& Loc, const FRotator& Rot, const FVector& Scale)
	{
		UStaticMeshComponent* Comp = CreateDefaultSubobject<UStaticMeshComponent>(Name);
		Comp->SetupAttachment(WeaponPivot);
		Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Comp->SetCastShadow(false);
		if (InMesh) Comp->SetStaticMesh(InMesh);
		Comp->SetRelativeLocation(Loc);
		Comp->SetRelativeRotation(Rot);
		Comp->SetRelativeScale3D(Scale);
		return Comp;
	};

	UStaticMesh* Cube = CubeFinder.Succeeded() ? CubeFinder.Object : nullptr;
	UStaticMesh* Cyl = CylFinder.Succeeded() ? CylFinder.Object : nullptr;

	// 科幻模块化第一人称枪模（机身 + 枪管 + 霓虹能量导轨 + 全息瞄具框 + 枪口核心）
	GunBody       = MakeGunPart(TEXT("GunBody"),       Cube, FVector(0.0f, 0.0f, 0.0f),   FRotator::ZeroRotator,    FVector(0.46f, 0.095f, 0.125f));
	GunBarrel     = MakeGunPart(TEXT("GunBarrel"),     Cyl,  FVector(32.0f, 0.0f, 1.8f),  FRotator(90.0f, 0.0f, 0.0f), FVector(0.042f, 0.042f, 0.34f));
	GunRailGlow   = MakeGunPart(TEXT("GunRailGlow"),   Cube, FVector(12.0f, 0.0f, 4.8f),  FRotator::ZeroRotator,    FVector(0.50f, 0.104f, 0.022f));
	GunOpticFrame = MakeGunPart(TEXT("GunOpticFrame"), Cube, FVector(-4.0f, 0.0f, 9.2f),  FRotator::ZeroRotator,    FVector(0.14f, 0.068f, 0.052f));
	MuzzleCore    = MakeGunPart(TEXT("MuzzleCore"),    Cube, FVector(50.0f, 0.0f, 1.8f),  FRotator::ZeroRotator,    FVector(0.05f, 0.05f, 0.05f));

	MuzzleLight = CreateDefaultSubobject<UPointLightComponent>(TEXT("MuzzleLight"));
	MuzzleLight->SetupAttachment(WeaponPivot);
	MuzzleLight->SetRelativeLocation(FVector(58.0f, 0.0f, 2.0f));
	MuzzleLight->SetIntensity(0.0f);
	MuzzleLight->SetAttenuationRadius(480.0f);
	MuzzleLight->SetCastShadows(false);
}

void ANeonRangeCharacter::BeginPlay()
{
	Super::BeginPlay();

	BodyMID = NeonMaterials::CreateNeonMID(this, FLinearColor(0.045f, 0.06f, 0.095f, 1.0f), 0.12f, 0.32f, 0.85f);
	RailMID = NeonMaterials::CreateNeonMID(this, GetWeaponAccentColor(), 14.0f, 0.12f, 0.1f);
	MuzzleMID = NeonMaterials::CreateNeonMID(this, GetWeaponAccentColor(), 18.0f, 0.1f, 0.0f);

	if (BodyMID)
	{
		GunBody->SetMaterial(0, BodyMID);
		GunBarrel->SetMaterial(0, BodyMID);
		GunOpticFrame->SetMaterial(0, BodyMID);
	}
	if (RailMID) GunRailGlow->SetMaterial(0, RailMID);
	if (MuzzleMID) MuzzleCore->SetMaterial(0, MuzzleMID);

	ApplyWeaponColors();

	if (APlayerController* PC = Cast<APlayerController>(GetController()))
	{
		FInputModeGameOnly Mode;
		PC->SetInputMode(Mode);
		PC->SetShowMouseCursor(false);
		bCursorFree = false;
	}
}

void ANeonRangeCharacter::SetupPlayerInputComponent(UInputComponent* PlayerInputComponent)
{
	Super::SetupPlayerInputComponent(PlayerInputComponent);
	if (!PlayerInputComponent) return;

	PlayerInputComponent->BindKey(EKeys::LeftMouseButton, IE_Pressed, this, &ANeonRangeCharacter::OnFirePressed);
	PlayerInputComponent->BindKey(EKeys::LeftMouseButton, IE_Released, this, &ANeonRangeCharacter::OnFireReleased);
	PlayerInputComponent->BindKey(EKeys::RightMouseButton, IE_Pressed, this, &ANeonRangeCharacter::OnADSPressed);
	PlayerInputComponent->BindKey(EKeys::RightMouseButton, IE_Released, this, &ANeonRangeCharacter::OnADSReleased);
	PlayerInputComponent->BindKey(EKeys::One, IE_Pressed, this, &ANeonRangeCharacter::SelectPulseRifle);
	PlayerInputComponent->BindKey(EKeys::Two, IE_Pressed, this, &ANeonRangeCharacter::SelectRailgun);
	PlayerInputComponent->BindKey(EKeys::R, IE_Pressed, this, &ANeonRangeCharacter::OnReloadOrRestart);
	PlayerInputComponent->BindKey(EKeys::F, IE_Pressed, this, &ANeonRangeCharacter::OnQuickRestart);
	PlayerInputComponent->BindKey(EKeys::P, IE_Pressed, this, &ANeonRangeCharacter::ToggleCursorCapture);
	PlayerInputComponent->BindKey(EKeys::SpaceBar, IE_Pressed, this, &ACharacter::Jump);
	PlayerInputComponent->BindKey(EKeys::SpaceBar, IE_Released, this, &ACharacter::StopJumping);
}

void ANeonRangeCharacter::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);

	APlayerController* PC = Cast<APlayerController>(GetController());
	float MouseDX = 0.0f;
	float MouseDY = 0.0f;

	if (PC && !bCursorFree)
	{
		// 直接轮询 WASD + Shift 冲刺，免去脆弱的二进制输入资产依赖
		const float Fwd = (PC->IsInputKeyDown(EKeys::W) ? 1.0f : 0.0f) - (PC->IsInputKeyDown(EKeys::S) ? 1.0f : 0.0f);
		const float Right = (PC->IsInputKeyDown(EKeys::D) ? 1.0f : 0.0f) - (PC->IsInputKeyDown(EKeys::A) ? 1.0f : 0.0f);
		const bool bSprint = PC->IsInputKeyDown(EKeys::LeftShift) && !bIsADS;
		GetCharacterMovement()->MaxWalkSpeed = bSprint ? 760.0f : (bIsADS ? 320.0f : 520.0f);

		if (Fwd != 0.0f) AddMovementInput(GetActorForwardVector(), Fwd);
		if (Right != 0.0f) AddMovementInput(GetActorRightVector(), Right);

		// 鼠标视角控制（开镜时灵敏度平滑降低便于精准爆头）
		PC->GetInputMouseDelta(MouseDX, MouseDY);
		const float Sens = bIsADS ? 0.36f : 0.58f;
		if (MouseDX != 0.0f) AddControllerYawInput(MouseDX * Sens);
		if (MouseDY != 0.0f) AddControllerPitchInput(-MouseDY * Sens);
	}

	// 将玩家活动范围轻柔约束在射击位区域内，防止误跳出靶场边界
	FVector Loc = GetActorLocation();
	const float ClampedX = FMath::Clamp(Loc.X, -420.0f, 240.0f);
	const float ClampedY = FMath::Clamp(Loc.Y, -780.0f, 780.0f);
	if (ClampedX != Loc.X || ClampedY != Loc.Y)
	{
		SetActorLocation(FVector(ClampedX, ClampedY, Loc.Z), true);
	}

	// 换弹计时
	if (bIsReloading)
	{
		ReloadTimer += DeltaTime;
		if (ReloadTimer >= ReloadDuration)
		{
			bIsReloading = false;
			ReloadTimer = 0.0f;
			CurrentAmmo = GetMaxAmmo();
			if (WeaponMode == ENeonWeaponMode::PulseRifle) PulseAmmo = CurrentAmmo;
			else RailAmmo = CurrentAmmo;
			NeonAudioSynth::PlayReloadClick(GetWorld());
		}
	}

	// 全自动连射冷却
	if (FireCooldown > 0.0f)
	{
		FireCooldown -= DeltaTime;
	}
	if (bFireHeld && !bIsReloading && FireCooldown <= 0.0f)
	{
		if (WeaponMode == ENeonWeaponMode::PulseRifle)
		{
			ExecuteShot();
		}
	}

	// FOV 开镜平滑缩放
	const float TargetFOV = bIsADS ? (WeaponMode == ENeonWeaponMode::Railgun ? 48.0f : 62.0f) : 90.0f;
	FirstPersonCamera->SetFieldOfView(FMath::FInterpTo(FirstPersonCamera->FieldOfView, TargetFOV, DeltaTime, 14.0f));

	// 枪模后坐力回弹、鼠标惯性摆动、走路起伏与换弹倾斜
	RecoilOffset = FMath::FInterpTo(RecoilOffset, 0.0f, DeltaTime, 18.0f);
	RecoilPitch = FMath::FInterpTo(RecoilPitch, 0.0f, DeltaTime, 16.0f);
	SwayOffset.X = FMath::FInterpTo(SwayOffset.X, FMath::Clamp(-MouseDX * 0.65f, -3.2f, 3.2f), DeltaTime, 10.0f);
	SwayOffset.Y = FMath::FInterpTo(SwayOffset.Y, FMath::Clamp(-MouseDY * 0.55f, -2.5f, 2.5f), DeltaTime, 10.0f);

	const float Speed2D = GetVelocity().Size2D();
	if (Speed2D > 20.0f && GetCharacterMovement()->IsMovingOnGround())
	{
		WalkBobPhase += DeltaTime * (Speed2D > 600.0f ? 13.0f : 9.0f);
	}
	else
	{
		WalkBobPhase = FMath::FInterpTo(WalkBobPhase, 0.0f, DeltaTime, 6.0f);
	}
	const float BobScale = (Speed2D > 20.0f ? (bIsADS ? 0.25f : 1.0f) : 0.0f);
	const float BobY = FMath::Cos(WalkBobPhase) * 0.9f * BobScale;
	const float BobZ = FMath::Abs(FMath::Sin(WalkBobPhase)) * -1.1f * BobScale;

	const FVector BasePos = bIsADS ? FVector(34.0f, 0.0f, -12.2f) : FVector(43.0f, 20.5f, -18.0f);
	const float ReloadDip = bIsReloading ? FMath::Sin(GetReloadProgress() * PI) * -11.0f : 0.0f;
	const FVector TargetGunPos = BasePos + FVector(-RecoilOffset, SwayOffset.X + BobY, SwayOffset.Y + BobZ + ReloadDip);
	WeaponPivot->SetRelativeLocation(FMath::VInterpTo(WeaponPivot->GetRelativeLocation(), TargetGunPos, DeltaTime, 18.0f));

	const float ReloadRoll = bIsReloading ? FMath::Sin(GetReloadProgress() * PI) * -32.0f : 0.0f;
	const FRotator TargetGunRot(RecoilPitch, SwayOffset.X * 0.9f, ReloadRoll);
	WeaponPivot->SetRelativeRotation(FMath::RInterpTo(WeaponPivot->GetRelativeRotation(), TargetGunRot, DeltaTime, 18.0f));

	// 准星动态扩散衰减
	const float MoveSpread = FMath::Clamp(Speed2D / 520.0f, 0.0f, 1.0f) * (bIsADS ? 2.0f : 8.0f);
	CrosshairBloom = FMath::FInterpTo(CrosshairBloom, MoveSpread, DeltaTime, 12.0f);

	// Lumen 枪口闪光衰减
	if (MuzzleFlashTimer > 0.0f)
	{
		MuzzleFlashTimer -= DeltaTime;
		const float A = FMath::Clamp(MuzzleFlashTimer / 0.055f, 0.0f, 1.0f);
		MuzzleLight->SetIntensity(A * (WeaponMode == ENeonWeaponMode::Railgun ? 18000.0f : 10000.0f));
		if (MuzzleMID) MuzzleMID->SetScalarParameterValue(TEXT("EmissivePower"), 12.0f + A * 42.0f);
	}
	else
	{
		MuzzleLight->SetIntensity(0.0f);
	}

	if (HitmarkerTimer > 0.0f)
	{
		HitmarkerTimer = FMath::Max(0.0f, HitmarkerTimer - DeltaTime);
	}
}

void ANeonRangeCharacter::OnFirePressed()
{
	if (bCursorFree)
	{
		ToggleCursorCapture();
		return;
	}
	if (ANeonRangeGameMode* GM = GetWorld()->GetAuthGameMode<ANeonRangeGameMode>())
	{
		if (GM->GetMatchState() == ENeonGameState::GameOver)
		{
			OnQuickRestart();
			return;
		}
	}
	bFireHeld = true;
	if (!bIsReloading && FireCooldown <= 0.0f)
	{
		ExecuteShot();
	}
}

void ANeonRangeCharacter::OnFireReleased()
{
	bFireHeld = false;
}

void ANeonRangeCharacter::OnADSPressed()
{
	bIsADS = true;
}

void ANeonRangeCharacter::OnADSReleased()
{
	bIsADS = false;
}

void ANeonRangeCharacter::SelectPulseRifle()
{
	if (WeaponMode == ENeonWeaponMode::PulseRifle) return;
	RailAmmo = CurrentAmmo;
	WeaponMode = ENeonWeaponMode::PulseRifle;
	CurrentAmmo = PulseAmmo;
	bIsReloading = false;
	ReloadTimer = 0.0f;
	ApplyWeaponColors();
	NeonAudioSynth::PlayReloadClick(GetWorld());
}

void ANeonRangeCharacter::SelectRailgun()
{
	if (WeaponMode == ENeonWeaponMode::Railgun) return;
	PulseAmmo = CurrentAmmo;
	WeaponMode = ENeonWeaponMode::Railgun;
	CurrentAmmo = RailAmmo;
	bIsReloading = false;
	ReloadTimer = 0.0f;
	ApplyWeaponColors();
	NeonAudioSynth::PlayReloadClick(GetWorld());
}

void ANeonRangeCharacter::OnReloadOrRestart()
{
	if (ANeonRangeGameMode* GM = GetWorld()->GetAuthGameMode<ANeonRangeGameMode>())
	{
		if (GM->GetMatchState() == ENeonGameState::GameOver)
		{
			OnQuickRestart();
			return;
		}
	}
	if (!bIsReloading && CurrentAmmo < GetMaxAmmo())
	{
		BeginReload();
	}
}

void ANeonRangeCharacter::OnQuickRestart()
{
	bIsReloading = false;
	ReloadTimer = 0.0f;
	PulseAmmo = 30;
	RailAmmo = 6;
	CurrentAmmo = GetMaxAmmo();
	if (ANeonRangeGameMode* GM = GetWorld()->GetAuthGameMode<ANeonRangeGameMode>())
	{
		GM->StartNewMatch();
	}
}

void ANeonRangeCharacter::ToggleCursorCapture()
{
	APlayerController* PC = Cast<APlayerController>(GetController());
	if (!PC) return;
	bCursorFree = !bCursorFree;
	PC->SetShowMouseCursor(bCursorFree);
	if (bCursorFree)
	{
		FInputModeGameAndUI Mode;
		PC->SetInputMode(Mode);
	}
	else
	{
		FInputModeGameOnly Mode;
		PC->SetInputMode(Mode);
	}
}

void ANeonRangeCharacter::BeginReload()
{
	bIsReloading = true;
	ReloadTimer = 0.0f;
	ReloadDuration = (WeaponMode == ENeonWeaponMode::Railgun) ? 1.25f : 0.92f;
	NeonAudioSynth::PlayReloadClick(GetWorld());
}

void ANeonRangeCharacter::ApplyWeaponColors()
{
	const FLinearColor Col = GetWeaponAccentColor();
	if (RailMID)
	{
		RailMID->SetVectorParameterValue(TEXT("BaseColor"), Col);
		RailMID->SetVectorParameterValue(TEXT("Color"), Col);
		RailMID->SetScalarParameterValue(TEXT("EmissivePower"), WeaponMode == ENeonWeaponMode::Railgun ? 20.0f : 14.0f);
	}
	if (MuzzleMID)
	{
		MuzzleMID->SetVectorParameterValue(TEXT("BaseColor"), Col);
		MuzzleMID->SetVectorParameterValue(TEXT("Color"), Col);
	}
	if (MuzzleLight)
	{
		MuzzleLight->SetLightColor(Col);
	}
	if (GunBarrel)
	{
		GunBarrel->SetRelativeScale3D(
			WeaponMode == ENeonWeaponMode::Railgun
				? FVector(0.055f, 0.055f, 0.48f)
				: FVector(0.042f, 0.042f, 0.34f));
	}
}

void ANeonRangeCharacter::ExecuteShot()
{
	if (CurrentAmmo <= 0)
	{
		BeginReload();
		return;
	}

	const bool bIsRail = (WeaponMode == ENeonWeaponMode::Railgun);
	CurrentAmmo -= 1;
	if (bIsRail) RailAmmo = CurrentAmmo;
	else PulseAmmo = CurrentAmmo;

	FireCooldown = bIsRail ? 0.44f : 0.115f;
	RecoilOffset = bIsRail ? 9.5f : 4.2f;
	RecoilPitch = bIsRail ? 8.5f : 3.2f;
	CrosshairBloom = FMath::Min(32.0f, CrosshairBloom + (bIsRail ? 18.0f : 7.5f));
	MuzzleFlashTimer = 0.055f;

	// 轻微相机后坐力上跳
	AddControllerPitchInput(bIsRail ? -0.45f : -0.14f);
	AddControllerYawInput(FMath::FRandRange(-0.08f, 0.08f));

	if (bIsRail) NeonAudioSynth::PlayRailgunShot(GetWorld());
	else NeonAudioSynth::PlayPulseShot(GetWorld());

	ANeonRangeGameMode* GM = GetWorld()->GetAuthGameMode<ANeonRangeGameMode>();
	if (GM) GM->RegisterShotFired();

	// 屏幕中心 Hitscan 射线检测
	const FVector CamStart = FirstPersonCamera->GetComponentLocation();
	const FVector CamDir = FirstPersonCamera->GetForwardVector();
	const FVector TraceEnd = CamStart + CamDir * 9500.0f;

	FHitResult Hit;
	FCollisionQueryParams Query(SCENE_QUERY_STAT(NeonShot), true, this);
	const bool bHit = GetWorld()->LineTraceSingleByChannel(Hit, CamStart, TraceEnd, ECC_Visibility, Query);
	const FVector BeamEnd = bHit ? Hit.ImpactPoint : TraceEnd;
	const FVector MuzzleWorld = MuzzleCore ? MuzzleCore->GetComponentLocation() : (CamStart + CamDir * 48.0f);

	// 生成霓虹激光弹道束
	FActorSpawnParameters SpawnP;
	SpawnP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	if (ANeonTracerActor* Tracer = GetWorld()->SpawnActor<ANeonTracerActor>(ANeonTracerActor::StaticClass(), MuzzleWorld, FRotator::ZeroRotator, SpawnP))
	{
		Tracer->InitBeam(MuzzleWorld, BeamEnd, GetWeaponAccentColor(), bIsRail ? 3.2f : 1.55f, bIsRail ? 0.16f : 0.08f);
	}

	if (bHit)
	{
		if (ANeonRangeTarget* Target = Cast<ANeonRangeTarget>(Hit.GetActor()))
		{
			const FNeonHitFeedback FB = Target->ApplyShotHit(bIsRail ? 3 : 1, Hit.ImpactPoint, Hit.ImpactNormal);
			HitmarkerTimer = 0.20f;
			bLastHitCrit = FB.bBullseye || FB.bIsBonus;
			if (FB.bIsDecoy) HitmarkerColor = FLinearColor(1.0f, 0.18f, 0.28f, 1.0f);
			else if (FB.bIsBonus) HitmarkerColor = FLinearColor(1.0f, 0.88f, 0.2f, 1.0f);
			else if (FB.bBullseye) HitmarkerColor = FLinearColor(0.25f, 1.0f, 0.68f, 1.0f);
			else HitmarkerColor = FLinearColor::White;

			if (GM) GM->RegisterTargetHit(FB, Hit.ImpactPoint);
		}
		else
		{
			ANeonSparkActor::SpawnBurst(GetWorld(), Hit.ImpactPoint, Hit.ImpactNormal, GetWeaponAccentColor(), 4, 240.0f);
			if (GM) GM->RegisterShotMissed();
		}
	}
	else if (GM)
	{
		GM->RegisterShotMissed();
	}

	if (CurrentAmmo <= 0)
	{
		BeginReload();
	}
}

int32 ANeonRangeCharacter::GetMaxAmmo() const
{
	return (WeaponMode == ENeonWeaponMode::Railgun) ? 6 : 30;
}

float ANeonRangeCharacter::GetReloadProgress() const
{
	if (!bIsReloading || ReloadDuration <= 0.0f) return 0.0f;
	return FMath::Clamp(ReloadTimer / ReloadDuration, 0.0f, 1.0f);
}

FLinearColor ANeonRangeCharacter::GetWeaponAccentColor() const
{
	return (WeaponMode == ENeonWeaponMode::Railgun)
		? FLinearColor(1.0f, 0.78f, 0.18f, 1.0f) // 流金磁轨
		: FLinearColor(0.20f, 0.80f, 1.0f, 1.0f); // 极光青蓝脉冲
}
